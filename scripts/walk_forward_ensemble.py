#!/usr/bin/env python
"""Walk-forward equal-weight ensemble of deterministic weather models."""

from __future__ import annotations

import argparse
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import mean

from polyweather.domain.models import SettlementStatistic
from polyweather.domain.predictions import ModelVersion
from polyweather.models.baseline import (
    NoClimatologyError,
    NoResidualsError,
    brier_score,
    expected_calibration_error,
    fit_climatology,
    fit_residuals,
    log_loss,
)
from polyweather.models.calibrate import (
    BetaCalibrator,
    IsotonicCalibrator,
    ProbabilityCalibrator,
    bracket_calibration_pairs,
    calibrate_probabilities,
    calibration_window,
)
from polyweather.models.calibration_artifacts import (
    CALIBRATION_ARTIFACT_SCHEMA,
    CALIBRATION_MODEL_FAMILY,
    write_calibration_artifact,
)
from polyweather.models.ensemble import average_probabilities
from polyweather.models.ensemble_artifacts import ENSEMBLE_MODEL_FAMILY
from polyweather.models.evaluation import (
    FORWARD_TEST_START,
    local_ladder,
    outcome_label,
)
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_MODELS = ("gfs_seamless", "ecmwf_ifs025")


@dataclass(frozen=True, slots=True)
class Prediction:
    station_id: str
    statistic: str
    target_date: date
    probabilities: dict[str, float]
    outcome: str


def _summarize(records: list[Prediction]) -> dict[str, float]:
    if not records:
        return {
            "n": 0.0,
            "brier": float("nan"),
            "logloss": float("nan"),
            "ece": float("nan"),
            "top1": float("nan"),
        }
    return {
        "n": float(len(records)),
        "brier": mean(brier_score(record.probabilities, record.outcome) for record in records),
        "logloss": mean(
            log_loss(record.probabilities, record.outcome, epsilon=1e-9) for record in records
        ),
        "ece": expected_calibration_error(
            (probability, label == record.outcome)
            for record in records
            for label, probability in record.probabilities.items()
        ),
        "top1": mean(
            max(record.probabilities, key=record.probabilities.__getitem__) == record.outcome
            for record in records
        ),
    }


def _format(metrics: dict[str, float]) -> str:
    return (
        f"n={int(metrics['n'])} brier={metrics['brier']:.4f} "
        f"logloss={metrics['logloss']:.4f} ece={metrics['ece']:.4f} "
        f"top1={metrics['top1']:.3f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS))
    parser.add_argument("--lead", type=int, default=1)
    parser.add_argument("--min-samples", type=int, default=60)
    parser.add_argument("--radius", type=int, default=8)
    parser.add_argument(
        "--calibration",
        choices=("isotonic", "beta"),
        default="isotonic",
        help="calibration map for the ensemble probabilities",
    )
    parser.add_argument("--calibration-min-pairs", type=int, default=500)
    parser.add_argument("--calibration-refit-days", type=int, default=7)
    parser.add_argument(
        "--calibration-window-days",
        type=int,
        default=0,
        help="rolling calibration window in days; 0 keeps the expanding window",
    )
    parser.add_argument(
        "--monthly",
        action="store_true",
        help="print monthly metrics for the ensemble window and calibrated ensemble",
    )
    parser.add_argument(
        "--label-pit",
        action="store_true",
        help="fit each target only with labels available by its cutoff",
    )
    parser.add_argument(
        "--label-settle-hour-utc",
        type=int,
        default=14,
        help="UTC hour on the target date used as the label cutoff (default: 14)",
    )
    parser.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    parser.add_argument(
        "--eval-start",
        type=date.fromisoformat,
        default=None,
        help="first target date included in metrics (calibration warms up from --start)",
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument(
        "--artifact-out",
        type=Path,
        default=None,
        help="write and register the final fitted calibration artifact",
    )
    parser.add_argument(
        "--model-version",
        default=None,
        help="registry version for --artifact-out",
    )
    args = parser.parse_args()
    eval_start = args.eval_start or args.start

    if len(args.models) < 2:
        parser.error("--models must contain at least two models")
    if len(set(args.models)) != len(args.models):
        parser.error("--models must not contain duplicates")
    if set(args.models) & {
        "ensemble",
        "raw_ensemble_window",
        "ensemble_calibrated",
        "climatology",
    }:
        parser.error("--models must not use reserved forecaster names")
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    if (args.artifact_out is None) != (args.model_version is None):
        parser.error("--artifact-out and --model-version must be used together")
    if args.model_version is not None and not args.model_version.strip():
        parser.error("--model-version must be non-empty")
    if args.artifact_out is not None:
        if args.end >= FORWARD_TEST_START:
            parser.error(
                "--artifact-out requires --end before the forward holdout "
                f"({FORWARD_TEST_START.isoformat()})",
            )
        if args.label_pit:
            parser.error("--artifact-out cannot be combined with --label-pit")
    if eval_start < args.start:
        parser.error("--eval-start must be on or after --start")
    if eval_start > args.end:
        parser.error("--eval-start must be on or before --end")
    if args.calibration_min_pairs < 1:
        parser.error("--calibration-min-pairs must be positive")
    if args.calibration_refit_days < 1:
        parser.error("--calibration-refit-days must be positive")
    if args.calibration_window_days < 0:
        parser.error("--calibration-window-days must be non-negative")
    if not 0 <= args.label_settle_hour_utc <= 23:
        parser.error("--label-settle-hour-utc must be in 0..23")
    calibration_enabled = not args.label_pit

    with PostgresStore(args.dsn) as store:
        sample_maps = {
            model: {
                (sample.station_id, sample.date_local, sample.statistic): sample
                for sample in store.training_samples(model=model, lead_days=args.lead)
            }
            for model in args.models
        }
        by_model_date = {model: defaultdict(list) for model in args.models}
        for model, samples in sample_maps.items():
            for sample in samples.values():
                by_model_date[model][sample.date_local].append(sample)

    keys = set.intersection(*(set(samples) for samples in sample_maps.values()))
    if not keys:
        print("no common samples across models")
        return 1
    by_date: dict[date, list[tuple[str, date, SettlementStatistic]]] = defaultdict(list)
    for key in sorted(keys, key=lambda item: (item[1], item[0], item[2].value)):
        by_date[key[1]].append(key)
    dates = sorted(
        {sample_date for samples in by_model_date.values() for sample_date in samples},
    )

    train = {
        model: [
            sample
            for sample_date, samples in sorted(by_model_date[model].items())
            if sample_date < args.start
            for sample in samples
        ]
        for model in args.models
    }
    forecasters = [
        *args.models,
        "ensemble",
        "raw_ensemble_window",
        "ensemble_calibrated",
        "climatology",
    ]
    predictions: dict[str, list[Prediction]] = {name: [] for name in forecasters}
    skipped: dict[str, int] = defaultdict(int)
    calibration_pairs: list[tuple[date, float, bool]] = []
    calibration_kinds: set[str] = set()
    calibrator: ProbabilityCalibrator | None = None
    calibration_fit_cutoff: date | None = None
    calibration_fit_pairs = 0
    next_calibration_refit = args.start

    for target_date in dates:
        if target_date < args.start:
            if not args.label_pit:
                for model in args.models:
                    train[model].extend(by_model_date[model].get(target_date, ()))
            continue
        if target_date > args.end:
            break
        if args.label_pit:
            cutoff = datetime.combine(
                target_date,
                time(args.label_settle_hour_utc),
                tzinfo=UTC,
            )
            with PostgresStore(args.dsn) as pit_store:
                train = {
                    model: list(
                        pit_store.training_samples(
                            model=model,
                            lead_days=args.lead,
                            end=target_date - timedelta(days=1),
                            label_as_of=cutoff,
                        ),
                    )
                    for model in args.models
                }
        keys_on_date = by_date.get(target_date, [])
        if not keys_on_date:
            if not args.label_pit:
                for model in args.models:
                    train[model].extend(by_model_date[model].get(target_date, ()))
            continue
        if calibration_enabled and target_date >= next_calibration_refit:
            window_pairs = calibration_window(
                calibration_pairs,
                target_date=target_date,
                window_days=args.calibration_window_days,
            )
            if len(window_pairs) >= args.calibration_min_pairs:
                if args.calibration == "beta":
                    fitted = BetaCalibrator.fit(window_pairs)
                else:
                    fitted = IsotonicCalibrator.fit(window_pairs)
                if fitted is not None:
                    calibrator = fitted
                    window_start = target_date - timedelta(
                        days=args.calibration_window_days,
                    )
                    fit_dates = [
                        observed
                        for observed, _, _ in calibration_pairs
                        if observed < target_date
                        and (
                            args.calibration_window_days == 0
                            or observed >= window_start
                        )
                    ]
                    if not fit_dates:
                        raise RuntimeError("calibration fit has no prior dates")
                    calibration_fit_cutoff = max(fit_dates)
                    calibration_fit_pairs = len(window_pairs)
                    next_calibration_refit = target_date + timedelta(
                        days=args.calibration_refit_days,
                    )

        residual_models = {
            model: fit_residuals(train[model], min_samples=args.min_samples)
            for model in args.models
        }
        try:
            climatology = fit_climatology(
                train[args.models[0]],
                min_samples=args.min_samples,
            )
        except NoClimatologyError:
            climatology = None

        date_calibration_pairs: list[tuple[float, bool]] = []
        record_prediction = target_date >= eval_start
        for key in keys_on_date:
            samples = {model: sample_maps[model][key] for model in args.models}
            center = sum(
                (sample.forecast_f for sample in samples.values()),
                Decimal(0),
            ) / Decimal(len(samples))
            ladder = local_ladder(center, radius=args.radius)
            observed = samples[args.models[0]].observed_f
            outcome = outcome_label(observed, ladder)
            if outcome is None:
                if record_prediction:
                    for forecaster in forecasters:
                        skipped[forecaster] += 1
                continue

            model_probabilities: dict[str, dict[str, float]] = {}
            for model, sample in samples.items():
                try:
                    probabilities = residual_models[model].bracket_probabilities(
                        station_id=sample.station_id,
                        statistic=sample.statistic,
                        model=sample.model,
                        lead_days=sample.lead_days,
                        month=target_date.month,
                        forecast_f=sample.forecast_f,
                        brackets=ladder,
                    )
                except NoResidualsError:
                    probabilities = {}
                if probabilities:
                    model_probabilities[model] = probabilities

            if len(model_probabilities) != len(args.models):
                if record_prediction:
                    for forecaster in forecasters:
                        skipped[forecaster] += 1
                continue

            if record_prediction:
                for model, probabilities in model_probabilities.items():
                    predictions[model].append(
                        Prediction(
                            station_id=samples[model].station_id,
                            statistic=samples[model].statistic.value,
                            target_date=target_date,
                            probabilities=probabilities,
                            outcome=outcome,
                        ),
                    )
            ensemble_probabilities = average_probabilities(model_probabilities.values())
            if record_prediction:
                predictions["ensemble"].append(
                    Prediction(
                        station_id=samples[args.models[0]].station_id,
                        statistic=samples[args.models[0]].statistic.value,
                        target_date=target_date,
                        probabilities=ensemble_probabilities,
                        outcome=outcome,
                    ),
                )
            if calibrator is not None and record_prediction:
                predictions["raw_ensemble_window"].append(
                    Prediction(
                        station_id=samples[args.models[0]].station_id,
                        statistic=samples[args.models[0]].statistic.value,
                        target_date=target_date,
                        probabilities=ensemble_probabilities,
                        outcome=outcome,
                    ),
                )
                predictions["ensemble_calibrated"].append(
                    Prediction(
                        station_id=samples[args.models[0]].station_id,
                        statistic=samples[args.models[0]].statistic.value,
                        target_date=target_date,
                        probabilities=calibrate_probabilities(
                            ensemble_probabilities,
                            calibrator,
                        ),
                        outcome=outcome,
                    ),
                )
            if calibration_enabled:
                date_calibration_pairs.extend(
                    bracket_calibration_pairs(ensemble_probabilities, ladder, observed),
                )

            if climatology is not None:
                try:
                    climate_probabilities = climatology.bracket_probabilities(
                        station_id=samples[args.models[0]].station_id,
                        statistic=samples[args.models[0]].statistic,
                        month=target_date.month,
                        brackets=ladder,
                    )
                except NoClimatologyError:
                    climate_probabilities = {}
                if climate_probabilities and record_prediction:
                    predictions["climatology"].append(
                        Prediction(
                            station_id=samples[args.models[0]].station_id,
                            statistic=samples[args.models[0]].statistic.value,
                            target_date=target_date,
                            probabilities=climate_probabilities,
                            outcome=outcome,
                        ),
                    )
                elif record_prediction:
                    skipped["climatology"] += 1
            elif record_prediction:
                skipped["climatology"] += 1

        if calibration_enabled:
            if date_calibration_pairs:
                calibration_kinds.add(samples[args.models[0]].statistic.value)
            calibration_pairs.extend(
                (target_date, probability, outcome)
                for probability, outcome in date_calibration_pairs
            )
        if not args.label_pit:
            for model in args.models:
                train[model].extend(by_model_date[model].get(target_date, ()))

    print(
        f"models={','.join(args.models)} lead={args.lead} "
        f"start={args.start} eval_start={eval_start} end={args.end} "
        f"min_samples={args.min_samples} radius={args.radius} "
        f"calibration_map={args.calibration} "
        f"calibration_min_pairs={args.calibration_min_pairs} "
        f"calibration_refit_days={args.calibration_refit_days} "
        f"calibration_window_days={args.calibration_window_days} "
        f"label_pit={args.label_pit} "
        f"calibration={'enabled' if calibration_enabled else 'disabled_pit'}",
    )
    for forecaster in forecasters:
        records = predictions[forecaster]
        print(f"\nforecaster={forecaster} skipped={skipped[forecaster]}")
        print(f"OVERALL {_format(_summarize(records))}")
        by_group: dict[tuple[str, str], list[Prediction]] = defaultdict(list)
        for record in records:
            by_group[(record.station_id, record.statistic)].append(record)
        for (station_id, statistic), group in sorted(by_group.items()):
            print(f"{station_id} {statistic}: {_format(_summarize(group))}")

    if args.monthly:
        for forecaster in ("raw_ensemble_window", "ensemble_calibrated"):
            by_month: dict[tuple[int, int], list[Prediction]] = defaultdict(list)
            for record in predictions[forecaster]:
                by_month[(record.target_date.year, record.target_date.month)].append(record)
            for (year, month), group in sorted(by_month.items()):
                print(f"{forecaster} {year}-{month:02d}: {_format(_summarize(group))}")

    if args.artifact_out is not None:
        assert args.model_version is not None
        if calibrator is None or calibration_fit_cutoff is None:
            print(
                "calibration artifact requested but no calibrator was fitted "
                f"(min_pairs={args.calibration_min_pairs})",
            )
            return 1
        if calibration_fit_cutoff >= FORWARD_TEST_START:
            print(
                f"refusing calibration artifact at {calibration_fit_cutoff}: "
                "forward holdout outcomes are reserved",
            )
            return 1
        version = args.model_version.strip()
        path = args.artifact_out.resolve()
        config = {
            "artifact_schema": CALIBRATION_ARTIFACT_SCHEMA,
            "model_version": version,
            "model_family": CALIBRATION_MODEL_FAMILY,
            "base_model_family": ENSEMBLE_MODEL_FAMILY,
            "base_models": list(args.models),
            "lead_days": args.lead,
            "kinds": sorted(calibration_kinds),
            "bracket_source": "synthetic_local_ladder",
            "ladder_radius": args.radius,
            "ladder_width": 2,
            "market_bracket_application": "unvalidated",
            "method": args.calibration,
            "data_cutoff": calibration_fit_cutoff.isoformat(),
            "n_pairs": calibration_fit_pairs,
            "min_pairs": args.calibration_min_pairs,
            "refit_days": args.calibration_refit_days,
            "window_days": args.calibration_window_days,
            "start": args.start.isoformat(),
            "end": args.end.isoformat(),
            "source_table": "previous_daily_forecasts",
            "label_table": "settlement_labels",
        }
        with PostgresStore(args.dsn) as store:
            existing = store.model_version_sha256(version)
            if existing is not None:
                print(f"model_version={version} already registered sha256={existing}")
                return 1
            artifact_sha256 = write_calibration_artifact(
                path,
                calibrator=calibrator,
                model_version=version,
                data_cutoff=calibration_fit_cutoff,
                config=config,
            )
            store.record_model_version(
                ModelVersion(
                    model_version=version,
                    model_family=CALIBRATION_MODEL_FAMILY,
                    data_cutoff=calibration_fit_cutoff,
                    config_hash=payload_hash(config),
                    config=config,
                    artifact_path=str(path),
                    artifact_sha256=artifact_sha256,
                ),
            )
            store.commit()
        print(
            f"calibration model_version={version} method={args.calibration} "
            f"pairs={calibration_fit_pairs} cutoff={calibration_fit_cutoff} "
            f"artifact={path} sha256={artifact_sha256}",
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
