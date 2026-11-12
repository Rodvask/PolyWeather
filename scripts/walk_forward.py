#!/usr/bin/env python
"""Walk-forward out-of-sample evaluation of settlement bracket forecasts."""

from __future__ import annotations

import argparse
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from statistics import mean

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
    IsotonicCalibrator,
    bracket_calibration_pairs,
    calibrate_probabilities,
    calibration_window,
)
from polyweather.models.evaluation import local_ladder, outcome_label
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


@dataclass(frozen=True, slots=True)
class Prediction:
    date: date
    station_id: str
    statistic: str
    forecast_f: Decimal
    observed_f: Decimal
    probabilities: dict[str, float]
    outcome: str
    bias_adjusted: Decimal | None = None


def _summarize(records: list[Prediction]) -> dict[str, float]:
    if not records:
        return {
            "n": 0.0,
            "brier": float("nan"),
            "logloss": float("nan"),
            "ece": float("nan"),
            "top1": float("nan"),
            "mae": float("nan"),
            "bias_mae": float("nan"),
        }
    brier = mean(brier_score(record.probabilities, record.outcome) for record in records)
    logloss = mean(
        log_loss(record.probabilities, record.outcome, epsilon=1e-9) for record in records
    )
    ece = expected_calibration_error(
        (probability, label == record.outcome)
        for record in records
        for label, probability in record.probabilities.items()
    )
    top1 = mean(
        max(record.probabilities, key=record.probabilities.__getitem__) == record.outcome
        for record in records
    )
    mae = mean(float(abs(record.observed_f - record.forecast_f)) for record in records)
    result = {
        "n": float(len(records)),
        "brier": brier,
        "logloss": logloss,
        "ece": ece,
        "top1": top1,
        "mae": mae,
    }
    adjusted = [record for record in records if record.bias_adjusted is not None]
    result["bias_mae"] = (
        mean(float(abs(record.observed_f - record.bias_adjusted)) for record in adjusted)
        if adjusted
        else float("nan")
    )
    return result


def _format(metrics: dict[str, float]) -> str:
    return (
        f"n={int(metrics['n'])} brier={metrics['brier']:.4f} "
        f"logloss={metrics['logloss']:.4f} ece={metrics['ece']:.4f} "
        f"top1={metrics['top1']:.3f} mae={metrics['mae']:.2f} "
        f"bias_mae={metrics['bias_mae']:.2f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--model", default="gfs_seamless")
    parser.add_argument("--lead", type=int, default=1)
    parser.add_argument("--min-samples", type=int, default=60)
    parser.add_argument("--radius", type=int, default=8)
    parser.add_argument("--calibration-min-pairs", type=int, default=500)
    parser.add_argument("--calibration-refit-days", type=int, default=7)
    parser.add_argument(
        "--calibration-window-days",
        type=int,
        default=0,
        help="rolling calibration window in days; 0 keeps the expanding window",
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
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    args = parser.parse_args()

    if args.end < args.start:
        parser.error("--end must be on or after --start")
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
        samples = list(store.training_samples(model=args.model, lead_days=args.lead))
    if not samples:
        print("no training samples; run backfill_previous.py first")
        return 1

    by_date: dict[date, list] = defaultdict(list)
    for sample in samples:
        by_date[sample.date_local].append(sample)
    dates = sorted(by_date)

    train = []
    predictions: dict[str, list[Prediction]] = {
        "empirical": [],
        "raw_calibration_window": [],
        "calibrated": [],
        "climatology": [],
    }
    skipped: dict[str, int] = defaultdict(int)
    calibration_pairs: list[tuple[date, float, bool]] = []
    calibrator: IsotonicCalibrator | None = None
    next_calibration_refit = args.start
    for target_date in dates:
        if target_date < args.start:
            if not args.label_pit:
                train.extend(by_date[target_date])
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
                train = list(
                    pit_store.training_samples(
                        model=args.model,
                        lead_days=args.lead,
                        end=target_date - timedelta(days=1),
                        label_as_of=cutoff,
                    ),
                )

        if calibration_enabled and target_date >= next_calibration_refit:
            window_pairs = calibration_window(
                calibration_pairs,
                target_date=target_date,
                window_days=args.calibration_window_days,
            )
            if len(window_pairs) >= args.calibration_min_pairs:
                fitted = IsotonicCalibrator.fit(window_pairs)
                if fitted is not None:
                    calibrator = fitted
                    next_calibration_refit = target_date + timedelta(
                        days=args.calibration_refit_days,
                    )

        residual_model = fit_residuals(train, min_samples=args.min_samples)
        climatology = fit_climatology(train, min_samples=args.min_samples)
        date_calibration_pairs: list[tuple[float, bool]] = []
        for sample in by_date[target_date]:
            ladder = local_ladder(sample.forecast_f, radius=args.radius)
            outcome = outcome_label(sample.observed_f, ladder)
            if outcome is None:
                skipped["empirical"] += 1
                skipped["climatology"] += 1
                if calibrator is not None:
                    skipped["raw_calibration_window"] += 1
                    skipped["calibrated"] += 1
                continue

            try:
                probabilities = residual_model.bracket_probabilities(
                    station_id=sample.station_id,
                    statistic=sample.statistic,
                    model=sample.model,
                    lead_days=sample.lead_days,
                    month=target_date.month,
                    forecast_f=sample.forecast_f,
                    brackets=ladder,
                )
                corrected = residual_model.point_forecast(
                    station_id=sample.station_id,
                    statistic=sample.statistic,
                    model=sample.model,
                    lead_days=sample.lead_days,
                    month=target_date.month,
                    forecast_f=sample.forecast_f,
                )
            except NoResidualsError:
                probabilities = {}
                corrected = None
            if probabilities:
                raw_record = Prediction(
                    date=target_date,
                    station_id=sample.station_id,
                    statistic=sample.statistic.value,
                    forecast_f=sample.forecast_f,
                    observed_f=sample.observed_f,
                    probabilities=probabilities,
                    outcome=outcome,
                    bias_adjusted=corrected,
                )
                predictions["empirical"].append(raw_record)
                if calibrator is not None:
                    predictions["raw_calibration_window"].append(raw_record)
                    predictions["calibrated"].append(
                        Prediction(
                            date=target_date,
                            station_id=sample.station_id,
                            statistic=sample.statistic.value,
                            forecast_f=sample.forecast_f,
                            observed_f=sample.observed_f,
                            probabilities=calibrate_probabilities(
                                probabilities,
                                calibrator,
                            ),
                            outcome=outcome,
                            bias_adjusted=corrected,
                        ),
                    )
                if calibration_enabled:
                    date_calibration_pairs.extend(
                        bracket_calibration_pairs(
                            probabilities,
                            ladder,
                            sample.observed_f,
                        ),
                    )
            else:
                skipped["empirical"] += 1
                if calibrator is not None:
                    skipped["raw_calibration_window"] += 1
                    skipped["calibrated"] += 1

            try:
                climate_probabilities = climatology.bracket_probabilities(
                    station_id=sample.station_id,
                    statistic=sample.statistic,
                    month=target_date.month,
                    brackets=ladder,
                )
            except NoClimatologyError:
                climate_probabilities = {}
            if climate_probabilities:
                predictions["climatology"].append(
                    Prediction(
                        date=target_date,
                        station_id=sample.station_id,
                        statistic=sample.statistic.value,
                        forecast_f=sample.forecast_f,
                        observed_f=sample.observed_f,
                        probabilities=climate_probabilities,
                        outcome=outcome,
                    ),
                )
            else:
                skipped["climatology"] += 1

        if calibration_enabled:
            calibration_pairs.extend(
                (target_date, probability, outcome)
                for probability, outcome in date_calibration_pairs
            )
        if not args.label_pit:
            train.extend(by_date[target_date])

    print(
        f"model={args.model} lead={args.lead} start={args.start} end={args.end} "
        f"min_samples={args.min_samples} radius={args.radius} "
        f"calibration_min_pairs={args.calibration_min_pairs} "
        f"calibration_refit_days={args.calibration_refit_days} "
        f"calibration_window_days={args.calibration_window_days} "
        f"label_pit={args.label_pit} "
        f"calibration={'enabled' if calibration_enabled else 'disabled_pit'}",
    )
    for forecaster, records in predictions.items():
        print(f"\nforecaster={forecaster} skipped={skipped[forecaster]}")
        print(f"OVERALL {_format(_summarize(records))}")
        by_group: dict[tuple[str, str], list[Prediction]] = defaultdict(list)
        for record in records:
            by_group[(record.station_id, record.statistic)].append(record)
        for (station_id, statistic), group_records in sorted(by_group.items()):
            print(f"{station_id} {statistic}: {_format(_summarize(group_records))}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
