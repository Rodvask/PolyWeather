#!/usr/bin/env python
"""Point-in-time evaluation of METAR nowcast anchors for daily extremes.

For every historical station/day the script reconstructs the settlement
statistic using only reports observed before a local cutoff hour, anchors the
forecast on that partial day, and scores the point error. It can then fit the
same empirical residual model used by the baseline walk-forward and score
bracket probabilities against the final label.

No weather observation timestamped after the cutoff is used for the anchor.
The observation's event timestamp is treated as its availability time, which is
a proxy: the archive does not contain the original dissemination timestamp.
"""

from __future__ import annotations

import argparse
import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from statistics import mean

from polyweather.domain.models import SettlementStatistic
from polyweather.domain.stations import initial_stations
from polyweather.features.nowcast import observed_so_far_f
from polyweather.models.baseline import (
    ForecastSample,
    NoResidualsError,
    brier_score,
    expected_calibration_error,
    fit_residuals,
    log_loss,
)
from polyweather.models.evaluation import local_ladder, outcome_label
from polyweather.models.nowcast import nowcast_anchor
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


@dataclass(frozen=True, slots=True)
class PointError:
    cutoff: int
    statistic: str
    method: str
    error_f: float


@dataclass(frozen=True, slots=True)
class Prediction:
    cutoff: int
    station_id: str
    statistic: str
    forecast_f: Decimal
    observed_f: Decimal
    probabilities: dict[str, float]
    outcome: str


def _summarize(predictions: list[Prediction]) -> dict[str, float]:
    if not predictions:
        return {
            "n": 0.0,
            "brier": float("nan"),
            "logloss": float("nan"),
            "ece": float("nan"),
            "top1": float("nan"),
        }
    return {
        "n": float(len(predictions)),
        "brier": mean(brier_score(record.probabilities, record.outcome) for record in predictions),
        "logloss": mean(
            log_loss(record.probabilities, record.outcome, epsilon=1e-9) for record in predictions
        ),
        "ece": expected_calibration_error(
            (probability, label == record.outcome)
            for record in predictions
            for label, probability in record.probabilities.items()
        ),
        "top1": mean(
            max(record.probabilities, key=record.probabilities.__getitem__) == record.outcome
            for record in predictions
        ),
    }


def _format(metrics: dict[str, float]) -> str:
    return (
        f"n={int(metrics['n'])} brier={metrics['brier']:.4f} "
        f"logloss={metrics['logloss']:.4f} ece={metrics['ece']:.4f} "
        f"top1={metrics['top1']:.3f}"
    )


def _evaluate_brackets(
    *,
    base_samples: list[ForecastSample],
    nowcast_samples: list[ForecastSample],
    cutoff: int,
    start: date,
    end: date,
    min_samples: int,
    radius: int,
    training_provider: (
        Callable[[date], tuple[list[ForecastSample], list[ForecastSample]]] | None
    ) = None,
) -> tuple[list[Prediction], list[Prediction], int]:
    base_by_date: dict[date, list[ForecastSample]] = defaultdict(list)
    nowcast_by_date: dict[date, list[ForecastSample]] = defaultdict(list)
    for sample in base_samples:
        base_by_date[sample.date_local].append(sample)
    for sample in nowcast_samples:
        nowcast_by_date[sample.date_local].append(sample)

    dates = sorted(nowcast_by_date)
    train_base: list[ForecastSample] = []
    train_nowcast: list[ForecastSample] = []
    forecast_records: list[Prediction] = []
    nowcast_records: list[Prediction] = []
    skipped = 0
    for target_date in dates:
        if target_date > end:
            break
        if target_date < start:
            if training_provider is None:
                train_base.extend(base_by_date[target_date])
                train_nowcast.extend(nowcast_by_date[target_date])
            continue
        if training_provider is not None:
            train_base, train_nowcast = training_provider(target_date)

        forecast_model = fit_residuals(train_base, min_samples=min_samples)
        nowcast_model = fit_residuals(train_nowcast, min_samples=min_samples)
        base_by_key = {
            (sample.station_id, sample.statistic): sample for sample in base_by_date[target_date]
        }
        for sample in nowcast_by_date[target_date]:
            base = base_by_key.get((sample.station_id, sample.statistic))
            if base is None:
                skipped += 1
                continue
            ladder = local_ladder(base.forecast_f, radius=radius)
            outcome = outcome_label(base.observed_f, ladder)
            if outcome is None:
                skipped += 1
                continue

            try:
                forecast_probabilities = forecast_model.bracket_probabilities(
                    station_id=base.station_id,
                    statistic=base.statistic,
                    model=base.model,
                    lead_days=base.lead_days,
                    month=target_date.month,
                    forecast_f=base.forecast_f,
                    brackets=ladder,
                )
            except NoResidualsError:
                forecast_probabilities = {}
            try:
                nowcast_probabilities = nowcast_model.bracket_probabilities(
                    station_id=sample.station_id,
                    statistic=sample.statistic,
                    model=sample.model,
                    lead_days=sample.lead_days,
                    month=target_date.month,
                    forecast_f=sample.forecast_f,
                    brackets=ladder,
                )
            except NoResidualsError:
                nowcast_probabilities = {}

            if forecast_probabilities:
                forecast_records.append(
                    Prediction(
                        cutoff=cutoff,
                        station_id=base.station_id,
                        statistic=base.statistic.value,
                        forecast_f=base.forecast_f,
                        observed_f=base.observed_f,
                        probabilities=forecast_probabilities,
                        outcome=outcome,
                    ),
                )
            else:
                skipped += 1
            if nowcast_probabilities:
                nowcast_records.append(
                    Prediction(
                        cutoff=cutoff,
                        station_id=sample.station_id,
                        statistic=sample.statistic.value,
                        forecast_f=sample.forecast_f,
                        observed_f=sample.observed_f,
                        probabilities=nowcast_probabilities,
                        outcome=outcome,
                    ),
                )
            else:
                skipped += 1

        if training_provider is None:
            train_base.extend(base_by_date[target_date])
            train_nowcast.extend(nowcast_by_date[target_date])
    return forecast_records, nowcast_records, skipped


def _parse_ints(raw: str) -> list[int]:
    values = [int(value.strip()) for value in raw.split(",") if value.strip()]
    if not values:
        raise argparse.ArgumentTypeError("expected at least one integer")
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--model", default="gfs_seamless")
    parser.add_argument("--lead", type=int, default=1)
    parser.add_argument("--cutoffs", type=_parse_ints, default=[12, 15, 18, 21])
    parser.add_argument(
        "--bracket-cutoffs",
        type=_parse_ints,
        default=[15, 18],
        help="local hours for the slower walk-forward bracket evaluation",
    )
    parser.add_argument("--late-high-hour", type=int, default=15)
    parser.add_argument("--min-samples", type=int, default=60)
    parser.add_argument("--radius", type=int, default=8)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2025, 3, 1))
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument("--skip-brackets", action="store_true")
    parser.add_argument(
        "--label-pit",
        action="store_true",
        help="fit bracket models only with labels available by each target cutoff",
    )
    parser.add_argument(
        "--label-settle-hour-utc",
        type=int,
        default=14,
        help="UTC hour on the target date used as the label cutoff (default: 14)",
    )
    args = parser.parse_args()

    if args.end < args.start:
        parser.error("--end must be on or after --start")
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")
    if args.radius < 0:
        parser.error("--radius must be non-negative")
    if not all(0 <= hour <= 23 for hour in args.cutoffs + args.bracket_cutoffs):
        parser.error("cutoffs must be in 0..23")
    missing_cutoffs = sorted(set(args.bracket_cutoffs) - set(args.cutoffs))
    if missing_cutoffs:
        parser.error(f"bracket cutoffs not in --cutoffs: {missing_cutoffs}")
    if not 0 <= args.label_settle_hour_utc <= 23:
        parser.error("--label-settle-hour-utc must be in 0..23")

    stations = {station.station_id: station for station in initial_stations()}
    with PostgresStore(args.dsn) as store:
        base_samples = list(
            store.training_samples(model=args.model, lead_days=args.lead),
        )
        if not base_samples:
            print("no training samples; run backfill_previous.py and backfill_labels.py first")
            return 1

        observed_by_cutoff: dict[int, dict[tuple[str, date, SettlementStatistic], Decimal]] = {
            cutoff: {} for cutoff in args.cutoffs
        }
        point_errors: list[PointError] = []
        nowcast_samples: dict[int, list[ForecastSample]] = {cutoff: [] for cutoff in args.cutoffs}
        for sample in base_samples:
            station = stations.get(sample.station_id)
            if station is None:
                continue
            for cutoff in args.cutoffs:
                observed = observed_by_cutoff[cutoff].get(
                    (sample.station_id, sample.date_local, sample.statistic),
                )
                if observed is None:
                    observed = observed_so_far_f(
                        store,
                        station,
                        sample.date_local,
                        sample.statistic,
                        cutoff,
                    )
                    if observed is None:
                        continue
                    observed_by_cutoff[cutoff][
                        (sample.station_id, sample.date_local, sample.statistic)
                    ] = observed
                anchor = nowcast_anchor(
                    sample.statistic,
                    observed_f=observed,
                    forecast_f=sample.forecast_f,
                    cutoff_hour=cutoff,
                    late_high_hour=args.late_high_hour,
                )
                nowcast_samples[cutoff].append(
                    ForecastSample(
                        station_id=sample.station_id,
                        date_local=sample.date_local,
                        statistic=sample.statistic,
                        model=f"nowcast@{cutoff}",
                        lead_days=cutoff,
                        forecast_f=anchor,
                        observed_f=sample.observed_f,
                    ),
                )
                point_errors.extend(
                    (
                        PointError(
                            cutoff,
                            sample.statistic.value,
                            "forecast",
                            float(abs(sample.observed_f - sample.forecast_f)),
                        ),
                        PointError(
                            cutoff,
                            sample.statistic.value,
                            "observed",
                            float(abs(sample.observed_f - observed)),
                        ),
                        PointError(
                            cutoff,
                            sample.statistic.value,
                            "anchor",
                            float(abs(sample.observed_f - anchor)),
                        ),
                    ),
                )

    anchor_maps: dict[int, dict[tuple[str, date, SettlementStatistic], Decimal]] = {
        cutoff: {
            (sample.station_id, sample.date_local, sample.statistic): sample.forecast_f
            for sample in samples
        }
        for cutoff, samples in nowcast_samples.items()
    }

    def training_provider(
        target_date: date,
        *,
        cutoff: int,
    ) -> tuple[list[ForecastSample], list[ForecastSample]]:
        label_cutoff = datetime.combine(
            target_date,
            time(args.label_settle_hour_utc),
            tzinfo=UTC,
        )
        with PostgresStore(args.dsn) as pit_store:
            base_asof = list(
                pit_store.training_samples(
                    model=args.model,
                    lead_days=args.lead,
                    end=target_date - timedelta(days=1),
                    label_as_of=label_cutoff,
                ),
            )
        anchor_map = anchor_maps[cutoff]
        nowcast_asof: list[ForecastSample] = []
        for sample in base_asof:
            anchor = anchor_map.get(
                (sample.station_id, sample.date_local, sample.statistic),
            )
            if anchor is None:
                continue
            nowcast_asof.append(
                ForecastSample(
                    station_id=sample.station_id,
                    date_local=sample.date_local,
                    statistic=sample.statistic,
                    model=f"nowcast@{cutoff}",
                    lead_days=cutoff,
                    forecast_f=anchor,
                    observed_f=sample.observed_f,
                ),
            )
        return base_asof, nowcast_asof

    print(
        f"model={args.model} lead={args.lead} samples={len(base_samples)} "
        f"start={args.start} end={args.end} late_high_hour={args.late_high_hour}",
    )
    print("\nPOINT MAE (all labeled samples, by local cutoff)")
    for cutoff in args.cutoffs:
        print(f"cutoff={cutoff}")
        for statistic in (SettlementStatistic.HIGHEST, SettlementStatistic.LOWEST):
            for method in ("forecast", "observed", "anchor"):
                errors = [
                    record.error_f
                    for record in point_errors
                    if record.cutoff == cutoff
                    and record.statistic == statistic.value
                    and record.method == method
                ]
                mae = f"{mean(errors):.3f}" if errors else "nan"
                print(
                    f"  {statistic.value:7s} {method:8s} n={len(errors):5d} mae={mae}",
                )

    if args.skip_brackets:
        return 0

    print("\nBRACKET WALK-FORWARD (same local ladder centered on the forecast)")
    for cutoff in args.bracket_cutoffs:
        records_by_model = _evaluate_brackets(
            base_samples=base_samples,
            nowcast_samples=nowcast_samples[cutoff],
            cutoff=cutoff,
            start=args.start,
            end=args.end,
            min_samples=args.min_samples,
            radius=args.radius,
            training_provider=(
                (lambda target_date, c=cutoff: training_provider(target_date, cutoff=c))
                if args.label_pit
                else None
            ),
        )
        forecast_records, nowcast_records, skipped = records_by_model
        print(f"cutoff={cutoff} skipped={skipped}")
        for name, records in (
            ("forecast", forecast_records),
            ("nowcast", nowcast_records),
        ):
            print(f"  {name}: {_format(_summarize(records))}")
            by_group: dict[tuple[str, str], list[Prediction]] = defaultdict(list)
            for record in records:
                by_group[(record.station_id, record.statistic)].append(record)
            for (station_id, statistic), group in sorted(by_group.items()):
                print(f"    {station_id} {statistic}: {_format(_summarize(group))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
