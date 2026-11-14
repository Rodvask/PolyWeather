#!/usr/bin/env python
"""Compare uncalibrated and calibrated ensemble predictions on settled targets.

The daily shadow cycle persists both an ``ensemble`` run and an
``ensemble+calibration`` candidate run. This read-only report pairs predictions
from the latest eligible run of each model for the same target, lead, station,
statistic, event and bracket, then scores both against the same settled label.

The paired delta is ``base - calibrated``: positive Brier/log-loss deltas mean
the calibrated candidate is better. Confidence intervals use a deterministic
cluster bootstrap over target/station/statistic/event ladders, not individual
brackets, because brackets within a ladder are not independent.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from statistics import mean

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, BracketKind, Unit
from polyweather.domain.settlement import convert_temperature
from polyweather.models.evaluation import FORWARD_TEST_START, station_decision_cutoff
from polyweather.models.prediction_eval import ScoredBracket, summarize_predictions
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
BASE_MODEL = "ensemble"
CALIBRATED_MODEL = "ensemble+calibration"


@dataclass(frozen=True, slots=True)
class PairedBracket:
    group: str
    label: str
    outcome: bool
    base_probability: float
    calibrated_probability: float


def _binary_log_loss(probability: float, outcome: bool, epsilon: float = 1e-9) -> float:
    clipped = min(max(probability, epsilon), 1.0 - epsilon)
    return -math.log(clipped if outcome else 1.0 - clipped)


def _brier(probability: float, outcome: bool) -> float:
    return (probability - float(outcome)) ** 2


def _latest_run_by_model(
    rows: list[tuple[object, ...]],
    model: str,
) -> dict[tuple[date, int, str], int]:
    """Pick the freshest eligible run per target, lead and station."""
    latest: dict[tuple[date, int, str], tuple[object, int]] = {}
    for row in rows:
        run_id, as_of, target, row_model, lead, station = row[:6]
        if row_model != model:
            continue
        key = (target, int(lead), str(station))
        candidate = (as_of, int(run_id))
        current = latest.get(key)
        if current is None or candidate > current:
            latest[key] = candidate
    return {key: int(run_id) for key, (_, run_id) in latest.items()}


def _cluster_bootstrap(
    values: dict[str, list[float]],
    *,
    samples: int,
    seed: int,
) -> tuple[float, float]:
    """Return a 95% percentile interval, resampling whole ladders."""
    clusters = list(values.values())
    if not clusters:
        return float("nan"), float("nan")
    rng = random.Random(seed)
    means = []
    for _ in range(samples):
        total = 0.0
        count = 0
        for _ in clusters:
            cluster = clusters[rng.randrange(len(clusters))]
            total += sum(cluster)
            count += len(cluster)
        means.append(total / count if count else float("nan"))
    means.sort()
    lower = means[int(0.025 * (len(means) - 1))]
    upper = means[int(0.975 * (len(means) - 1))]
    return lower, upper


def _metrics(rows: list[ScoredBracket]) -> dict[str, float | None]:
    metrics = summarize_predictions(rows)
    return {
        name: value if math.isfinite(value) else None
        for name, value in metrics.items()
    }


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.4f}"


def _pair_rows(
    rows: list[tuple[object, ...]],
    *,
    start: date,
    end: date,
    lead: int | None,
    decision_cutoff: bool,
) -> tuple[list[PairedBracket], dict[str, int]]:
    skipped = {
        "late_rows": 0,
        "metadata_mismatch": 0,
        "missing_pairs": 0,
        "incomplete_groups": 0,
    }
    eligible = []
    for row in rows:
        run_id, as_of, target, model, row_lead, station = row[:6]
        if target < start or target > end:
            continue
        if lead is not None and int(row_lead) != lead:
            continue
        if decision_cutoff:
            cutoff = station_decision_cutoff(
                target,
                str(station),
                cutoff_hour=15,
                grace_minutes=15,
            )
            if as_of > cutoff:
                skipped["late_rows"] += 1
                continue
        eligible.append(row)

    base_runs = _latest_run_by_model(eligible, BASE_MODEL)
    calibrated_runs = _latest_run_by_model(eligible, CALIBRATED_MODEL)
    base: dict[tuple[object, ...], tuple[object, ...]] = {}
    calibrated: dict[tuple[object, ...], tuple[object, ...]] = {}
    for row in eligible:
        run_id, _as_of, target, model, row_lead, station, statistic, event = row[:8]
        if model == BASE_MODEL:
            if base_runs.get((target, int(row_lead), str(station))) != run_id:
                continue
            key = (target, int(row_lead), str(station), statistic, event, row[8])
            base[key] = row
        elif model == CALIBRATED_MODEL:
            if calibrated_runs.get((target, int(row_lead), str(station))) != run_id:
                continue
            key = (target, int(row_lead), str(station), statistic, event, row[8])
            calibrated[key] = row

    pairs: list[PairedBracket] = []
    for key, base_row in base.items():
        calibrated_row = calibrated.get(key)
        if calibrated_row is None:
            skipped["missing_pairs"] += 1
            continue
        base_meta = (base_row[9], base_row[10], base_row[11], base_row[12])
        calibrated_meta = (
            calibrated_row[9],
            calibrated_row[10],
            calibrated_row[11],
            calibrated_row[12],
        )
        if base_meta != calibrated_meta:
            skipped["metadata_mismatch"] += 1
            continue
        bracket = Bracket(
            label=str(base_row[8]),
            kind=BracketKind(str(base_row[9])),
            low=base_row[10],
            high=base_row[11],
            unit=Unit(str(base_row[12])),
        )
        label_value = Decimal(base_row[14])
        label_unit = Unit(str(base_row[15]))
        if label_unit != bracket.unit:
            label_value = convert_temperature(label_value, label_unit, bracket.unit)
        target, row_lead, station, statistic, event, label = key
        group = f"{target}:{row_lead}:{station}:{statistic}:{event or statistic}"
        pairs.append(
            PairedBracket(
                group=group,
                label=label,
                outcome=bracket_contains(bracket, label_value),
                base_probability=float(base_row[13]),
                calibrated_probability=float(calibrated_row[13]),
            ),
        )

    by_group: dict[str, list[PairedBracket]] = defaultdict(list)
    for pair in pairs:
        by_group[pair.group].append(pair)
    valid_groups = set()
    for group, group_pairs in by_group.items():
        if sum(pair.outcome for pair in group_pairs) != 1:
            skipped["incomplete_groups"] += 1
            continue
        valid_groups.add(group)
    return [pair for pair in pairs if pair.group in valid_groups], skipped


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=FORWARD_TEST_START)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--lead", type=int, default=None)
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=20261114)
    parser.add_argument("--no-decision-cutoff", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-out", type=Path, help="write the JSON payload to PATH")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.lead is not None and not 1 <= args.lead <= 7:
        parser.error("--lead must be in 1..7")
    if args.bootstrap < 1:
        parser.error("--bootstrap must be positive")

    with PostgresStore(args.dsn) as store:
        rows = store.conn.execute(
            """
            WITH latest_labels AS (
                SELECT DISTINCT ON (station_id, date_local, statistic)
                    station_id, date_local, statistic, value, unit
                FROM settlement_labels
                WHERE source IN ('nws_cli', 'metar_routine')
                ORDER BY station_id, date_local, statistic,
                         CASE source WHEN 'nws_cli' THEN 0 ELSE 1 END,
                         computed_at DESC, revision DESC, label_id DESC
            )
            SELECT r.run_id, r.as_of, r.target_date, r.model, r.lead_days,
                   p.station_id, p.statistic, p.event_id, p.bracket_label,
                   p.bracket_kind, p.bracket_low, p.bracket_high,
                   p.bracket_unit, p.probability, l.value, l.unit
            FROM prediction_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            JOIN latest_labels l
              ON l.station_id = p.station_id
             AND l.date_local = r.target_date
             AND l.statistic = p.statistic
            WHERE r.model IN (%s, %s)
              AND r.target_date BETWEEN %s AND %s
            ORDER BY r.run_id, p.station_id, p.statistic, p.bracket_label
            """,
            (BASE_MODEL, CALIBRATED_MODEL, args.start, args.end),
        ).fetchall()

    pairs, skipped = _pair_rows(
        list(rows),
        start=args.start,
        end=args.end,
        lead=args.lead,
        decision_cutoff=not args.no_decision_cutoff,
    )
    groups: dict[str, list[PairedBracket]] = defaultdict(list)
    for pair in pairs:
        groups[pair.group].append(pair)
    base_rows = [
        ScoredBracket(
            group=pair.group,
            label=pair.label,
            probability=pair.base_probability,
            outcome=pair.outcome,
        )
        for pair in pairs
    ]
    calibrated_rows = [
        ScoredBracket(
            group=pair.group,
            label=pair.label,
            probability=pair.calibrated_probability,
            outcome=pair.outcome,
        )
        for pair in pairs
    ]
    base_metrics = _metrics(base_rows)
    calibrated_metrics = _metrics(calibrated_rows)
    brier_deltas: dict[str, list[float]] = defaultdict(list)
    logloss_deltas: dict[str, list[float]] = defaultdict(list)
    for pair in pairs:
        brier_deltas[pair.group].append(
            _brier(pair.base_probability, pair.outcome)
            - _brier(pair.calibrated_probability, pair.outcome),
        )
        logloss_deltas[pair.group].append(
            _binary_log_loss(pair.base_probability, pair.outcome)
            - _binary_log_loss(pair.calibrated_probability, pair.outcome),
        )
    if pairs:
        brier_mean: float | None = mean(
            value for values in brier_deltas.values() for value in values
        )
        logloss_mean: float | None = mean(
            value for values in logloss_deltas.values() for value in values
        )
        brier_ci = _cluster_bootstrap(
            brier_deltas,
            samples=args.bootstrap,
            seed=args.seed,
        )
        logloss_ci = _cluster_bootstrap(
            logloss_deltas,
            samples=args.bootstrap,
            seed=args.seed,
        )
    else:
        brier_mean = None
        logloss_mean = None
        brier_ci = (float("nan"), float("nan"))
        logloss_ci = (float("nan"), float("nan"))

    payload = {
        "status": "ok" if pairs else "no_pairs",
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "lead": args.lead,
        "pairs": len(pairs),
        "groups": len(groups),
        "base": {"model": BASE_MODEL, "metrics": base_metrics},
        "calibrated": {
            "model": CALIBRATED_MODEL,
            "metrics": calibrated_metrics,
        },
        "delta": {
            "definition": "base - calibrated; positive favors calibrated",
            "brier": brier_mean if pairs else None,
            "brier_ci95": list(brier_ci) if pairs else [None, None],
            "logloss": logloss_mean if pairs else None,
            "logloss_ci95": list(logloss_ci) if pairs else [None, None],
        },
        "skipped": skipped,
    }
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {args.json_out}")
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False))
    elif not pairs:
        print(
            f"no paired calibration predictions between {args.start} and {args.end}"
            f" skipped={skipped}",
        )
    else:
        print(
            f"paired calibration A/B start={args.start} end={args.end} "
            f"pairs={len(pairs)} groups={len(groups)}",
        )
        print(
            f"base       n={base_metrics['n']} "
            f"brier={_fmt(base_metrics['brier'])} "
            f"logloss={_fmt(base_metrics['logloss'])}",
        )
        print(
            f"calibrated n={calibrated_metrics['n']} "
            f"brier={_fmt(calibrated_metrics['brier'])} "
            f"logloss={_fmt(calibrated_metrics['logloss'])}",
        )
        print(
            f"delta brier={brier_mean:+.5f} "
            f"ci95=[{_fmt(brier_ci[0])}, {_fmt(brier_ci[1])}]",
        )
        print(
            f"delta logloss={logloss_mean:+.5f} "
            f"ci95=[{_fmt(logloss_ci[0])}, {_fmt(logloss_ci[1])}]",
        )
        print(f"skipped {skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
