#!/usr/bin/env python
"""Validate the drift signal against subsequent forecast residuals.

For each scope and historical cutoff, the detector sees only residuals up to
that cutoff; the outcome is the error in the following ``--horizon`` days.
This is a descriptive forward check, not a promotion gate and not a substitute
for settled prediction evaluation. It never writes to Postgres.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from statistics import fmean, median
from typing import Any

from polyweather.models.drift import ResidualPoint, detect_residual_drift
from polyweather.models.drift_data import load_residual_points
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


@dataclass(frozen=True, slots=True)
class DriftOutcome:
    status: str
    risk_multiplier: float
    current_mae: float
    future_mae: float
    future_bias: float
    future_ratio: float | None
    worse: bool


def _future_stats(
    points: list[ResidualPoint],
    *,
    cutoff: date,
    horizon: int,
) -> tuple[int, float, float] | None:
    future = [
        point for point in points if cutoff < point.date_local <= cutoff + timedelta(days=horizon)
    ]
    if not future:
        return None
    return (
        len(future),
        fmean(abs(point.error_f) for point in future),
        fmean(point.error_f for point in future),
    )


def evaluate_scope(
    points: list[ResidualPoint],
    *,
    start: date,
    end: date,
    horizon: int,
    step_days: int,
    min_future_samples: int,
    future_points: list[ResidualPoint] | None = None,
    **drift_kwargs: Any,
) -> list[DriftOutcome]:
    outcomes: list[DriftOutcome] = []
    cutoff = start
    while cutoff <= end:
        result = detect_residual_drift(points, end_date=cutoff, **drift_kwargs)
        if result.status != "insufficient":
            future = _future_stats(
                points if future_points is None else future_points,
                cutoff=cutoff,
                horizon=horizon,
            )
            if future is not None and future[0] >= min_future_samples:
                future_mae = future[1]
                current_mae = result.recent.mae
                outcomes.append(
                    DriftOutcome(
                        status=result.status,
                        risk_multiplier=result.risk_multiplier,
                        current_mae=current_mae,
                        future_mae=future_mae,
                        future_bias=future[2],
                        future_ratio=(
                            future_mae / current_mae if current_mae > 1e-12 else None
                        ),
                        worse=future_mae > current_mae,
                    )
                )
        cutoff += timedelta(days=step_days)
    return outcomes


def summarize_outcomes(outcomes: list[DriftOutcome]) -> dict[str, dict[str, float | int | None]]:
    by_status: dict[str, list[DriftOutcome]] = defaultdict(list)
    for outcome in outcomes:
        by_status[outcome.status].append(outcome)
    summary: dict[str, dict[str, float | int | None]] = {}
    for status, items in sorted(by_status.items()):
        ratios = [item.future_ratio for item in items if item.future_ratio is not None]
        summary[status] = {
            "observations": len(items),
            "current_mae": fmean(item.current_mae for item in items),
            "future_mae": fmean(item.future_mae for item in items),
            "future_ratio_mean": fmean(ratios) if ratios else None,
            "future_ratio_median": median(ratios) if ratios else None,
            "future_bias": fmean(item.future_bias for item in items),
            "worse_share": fmean(1.0 if item.worse else 0.0 for item in items),
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    parser.add_argument("--horizon", type=int, default=7)
    parser.add_argument("--step", type=int, default=1)
    parser.add_argument("--recent-days", type=int, default=14)
    parser.add_argument("--reference-days", type=int, default=28)
    parser.add_argument("--min-samples", type=int, default=5)
    parser.add_argument("--min-future-samples", type=int, default=5)
    parser.add_argument(
        "--label-mode",
        choices=("pit", "retrospective"),
        default="pit",
        help="pit filters labels to each cutoff as-of; retrospective uses latest (not PIT)",
    )
    parser.add_argument(
        "--label-settle-hour-utc",
        type=int,
        default=14,
        help="UTC hour on cutoff+1 when the label is assumed available (default: 14)",
    )
    parser.add_argument("--station", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--lead", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if args.horizon < 1:
        parser.error("--horizon must be positive")
    if args.step < 1:
        parser.error("--step must be positive")
    if args.recent_days < 1 or args.reference_days < 1:
        parser.error("--recent-days and --reference-days must be positive")
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")
    if args.min_future_samples < 1:
        parser.error("--min-future-samples must be positive")
    if not 0 <= args.label_settle_hour_utc <= 23:
        parser.error("--label-settle-hour-utc must be in 0..23")
    stations = _csv(args.station)
    models = _csv(args.model)
    try:
        leads = {int(value) for value in _csv(args.lead)}
    except ValueError:
        parser.error("--lead values must be integers")
    if any(lead < 1 for lead in leads):
        parser.error("--lead values must be positive")

    with PostgresStore(args.dsn) as store:
        latest = store.conn.execute("SELECT max(date_local) FROM settlement_labels").fetchone()[0]
        if latest is None:
            print("no settlement labels")
            return 0
        requested_end = args.end or latest
        end = min(requested_end, latest - timedelta(days=args.horizon))
        start = args.start or (end - timedelta(days=60))
        if start > end:
            print(f"no evaluable cutoffs start={start} end={end} latest={latest}")
            return 1
        load_start = start - timedelta(days=args.recent_days + args.reference_days)
        latest_grouped, skipped_unit = load_residual_points(
            store,
            start=load_start,
            end=latest,
            stations=stations,
            models=models,
            leads=leads,
        )
        outcomes: list[DriftOutcome] = []
        scopes: set[tuple[str, str, int, str]] = set()
        cutoff = start
        while cutoff <= end:
            if args.label_mode == "pit":
                label_as_of = datetime.combine(
                    cutoff + timedelta(days=1),
                    time(args.label_settle_hour_utc),
                    tzinfo=UTC,
                )
                signal_grouped, _ = load_residual_points(
                    store,
                    start=load_start,
                    end=cutoff,
                    stations=stations,
                    models=models,
                    leads=leads,
                    label_as_of=label_as_of,
                )
            else:
                signal_grouped = latest_grouped
            scopes.update(signal_grouped)
            for scope, points in signal_grouped.items():
                outcomes.extend(
                    evaluate_scope(
                        points,
                        future_points=latest_grouped.get(scope, []),
                        start=cutoff,
                        end=cutoff,
                        horizon=args.horizon,
                        step_days=1,
                        min_future_samples=args.min_future_samples,
                        recent_days=args.recent_days,
                        reference_days=args.reference_days,
                        min_samples=args.min_samples,
                    )
                )
            cutoff += timedelta(days=args.step)
    summary = summarize_outcomes(outcomes)
    payload = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "latest_label": latest.isoformat(),
        "horizon_days": args.horizon,
        "step_days": args.step,
        "label_mode": args.label_mode,
        "label_settle_hour_utc": args.label_settle_hour_utc,
        "scopes": len(scopes),
        "observations": len(outcomes),
        "skipped_unit": skipped_unit,
        "by_status": summary,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"window={start}..{end} latest={latest} horizon={args.horizon}d "
            f"step={args.step}d labels={args.label_mode} scopes={len(scopes)} "
            f"observations={len(outcomes)} skipped_unit={skipped_unit}",
        )
        if args.label_mode == "pit" and not outcomes:
            print(
                "pit: no labels were computed by any cutoff as-of; historical "
                "labels may be backfilled. Use --label-mode retrospective "
                "(not PIT) for a descriptive run."
            )
        print("status observations current_mae future_mae future_ratio worse_share future_bias")
        for status, values in summary.items():
            ratio = values["future_ratio_mean"]
            ratio_text = "none" if ratio is None else f"{ratio:.3f}"
            print(
                f"{status:>10} {values['observations']:>12} "
                f"{values['current_mae']:>11.3f} {values['future_mae']:>10.3f} "
                f"{ratio_text:>12} {values['worse_share']:>11.3f} "
                f"{values['future_bias']:>+10.3f}",
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
