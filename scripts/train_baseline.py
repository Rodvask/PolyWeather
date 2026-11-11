#!/usr/bin/env python
"""Evaluate the empirical residual baseline on a time-ordered split."""

from __future__ import annotations

import argparse
import os
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean

from polyweather.models.baseline import (
    EmpiricalResidualModel,
    ForecastSample,
    NoResidualsError,
    brier_score,
    fit_residuals,
)
from polyweather.models.evaluation import local_ladder, outcome_label
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _evaluate(
    model: EmpiricalResidualModel,
    samples: list[ForecastSample],
) -> dict[str, float]:
    errors: list[float] = []
    briers: list[float] = []
    top1 = 0
    covered = 0
    for sample in samples:
        ladder = local_ladder(sample.forecast_f)
        outcome = outcome_label(sample.observed_f, ladder)
        if outcome is None:
            continue
        try:
            probabilities = model.bracket_probabilities(
                station_id=sample.station_id,
                statistic=sample.statistic,
                model=sample.model,
                lead_days=sample.lead_days,
                month=sample.date_local.month,
                forecast_f=sample.forecast_f,
                brackets=ladder,
            )
            group = model.select(
                station_id=sample.station_id,
                statistic=sample.statistic,
                model=sample.model,
                lead_days=sample.lead_days,
                month=sample.date_local.month,
            )
        except NoResidualsError:
            continue
        distribution = group.distribution(sample.forecast_f)
        errors.append(float(abs(sample.observed_f - sample.forecast_f)))
        briers.append(brier_score(probabilities, outcome))
        if probabilities:
            top1 += int(max(probabilities, key=probabilities.__getitem__) == outcome)
        covered += int(distribution[0] <= sample.observed_f <= distribution[-1])
    count = len(briers)
    return {
        "n": float(count),
        "mae": mean(errors) if errors else float("nan"),
        "brier": mean(briers) if briers else float("nan"),
        "top1": top1 / count if count else float("nan"),
        "range_coverage": covered / count if count else float("nan"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--model", default="gfs_seamless")
    parser.add_argument("--lead", type=int, default=1)
    parser.add_argument("--min-samples", type=int, default=30)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument(
        "--cutoff",
        type=date.fromisoformat,
        help="First test date; defaults to the 80th percentile of distinct label dates",
    )
    args = parser.parse_args()

    with PostgresStore(args.dsn) as store:
        samples = list(
            store.training_samples(
                model=args.model,
                lead_days=args.lead,
                start=args.start,
                end=args.end,
            )
        )

    if not samples:
        print("no training samples; run backfill_previous.py first")
        return 1

    dates = sorted({sample.date_local for sample in samples})
    cutoff = args.cutoff or dates[int(len(dates) * 0.8)]
    train = [sample for sample in samples if sample.date_local < cutoff]
    test = [sample for sample in samples if sample.date_local >= cutoff]
    if not train or not test:
        print(f"invalid split: train={len(train)} test={len(test)} cutoff={cutoff}")
        return 1

    model = fit_residuals(train, min_samples=args.min_samples)
    print(
        f"model={args.model} lead={args.lead} train={len(train)} test={len(test)} "
        f"cutoff={cutoff} groups={len(model.groups)}",
    )
    by_group: dict[tuple[str, str], list[ForecastSample]] = defaultdict(list)
    for sample in test:
        by_group[(sample.station_id, sample.statistic.value)].append(sample)
    for (station_id, statistic), group_samples in sorted(by_group.items()):
        metrics = _evaluate(model, group_samples)
        print(
            f"{station_id} {statistic} n={int(metrics['n'])} "
            f"mae={metrics['mae']:.2f} brier={metrics['brier']:.4f} "
            f"top1={metrics['top1']:.3f} coverage={metrics['range_coverage']:.3f}",
        )
    overall = _evaluate(model, test)
    print(
        f"OVERALL n={int(overall['n'])} mae={overall['mae']:.2f} "
        f"brier={overall['brier']:.4f} top1={overall['top1']:.3f} "
        f"coverage={overall['range_coverage']:.3f}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
