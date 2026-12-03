#!/usr/bin/env python
"""Score persisted bracket predictions against settled labels and fresh books.

Only timestamped `book` quotes are used for the market comparison; Gamma and
stale books remain context, not market truth. CLI labels win over METAR labels
for the same station/date/statistic. By default snapshots after 15:00 local
(plus a 15-minute scheduler grace) are rejected, then only the latest remaining
snapshot per ``(model_version, target_date, lead_days, station)`` is scored;
``--all-runs`` scores every eligible duplicate for audit.

Metrics include Brier, log loss, ECE, calibration slope and top-1. With
``--aggregate`` the JSON also carries 10-bin reliability; ``--reliability``
prints that table. ``--aggregate`` also breaks every version down per station
so a challenger gate can see whether a gain is driven by one station; a
station with fewer than 10 settled ladders is flagged insufficient and reports
no calibration slope. A single outcome class leaves the slope undefined.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, BracketKind, Unit
from polyweather.domain.settlement import convert_temperature
from polyweather.models.evaluation import FORWARD_TEST_START, station_decision_cutoff
from polyweather.models.prediction_eval import (
    ScoredBracket,
    StationScore,
    reliability_bins,
    select_latest_runs,
    summarize_predictions,
    summarize_stations,
)
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _load_forward_lock(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("forward lock must be a JSON object")
    declared = payload.pop("manifest_sha256", None)
    if not declared or declared != payload_hash(payload):
        raise ValueError("forward manifest SHA-256 does not match its contents")
    if payload.get("schema_version") != 1:
        raise ValueError("unsupported forward lock schema")
    if not isinstance(payload.get("models"), list):
        raise ValueError("forward lock models must be a list")
    return payload




def _clean_metrics(metrics: dict[str, float]) -> dict[str, float | None]:
    return {
        name: value if math.isfinite(value) else None
        for name, value in metrics.items()
    }


def _print_json(payload: dict[str, object]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False))


def _fmt_value(value: float | None) -> str:
    return "-" if value is None else f"{value:.4f}"


def _format_station(score: StationScore) -> str:
    metrics = score.metrics
    finite = _clean_metrics(metrics)
    return (
        f"  station={score.station} ladders={score.n_ladders} "
        f"sufficient={str(score.sufficient).lower()} "
        f"brier={metrics['brier']:.4f} logloss={metrics['logloss']:.4f} "
        f"slope={_fmt_value(finite.get('calibration_slope'))} "
        f"market_n={int(metrics['n_market'])} "
        f"skill={_fmt_value(finite.get('skill'))}"
    )


def _format(metrics: dict[str, float]) -> str:
    return (
        f"n={int(metrics['n'])} brier={metrics['brier']:.4f} "
        f"logloss={metrics['logloss']:.4f} ece={metrics['ece']:.4f} "
        f"slope={_fmt_value(metrics.get('calibration_slope'))} "
        f"top1={metrics['top1']:.3f} market_n={int(metrics['n_market'])} "
        f"model_brier_market={metrics['model_brier_market']:.4f} "
        f"market_brier={metrics['market_brier']:.4f} "
        f"market_logloss={metrics['market_logloss']:.4f} "
        f"skill={metrics['skill']:+.4f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument(
        "--forward-only",
        action="store_true",
        help="reject targets before the blind forward split (2026-11-10)",
    )
    parser.add_argument(
        "--include-unregistered",
        action="store_true",
        help="also score runs whose model_version has no artifact registry row",
    )
    parser.add_argument(
        "--all-runs",
        action="store_true",
        help="score every persisted snapshot instead of the latest per model/target/lead/station",
    )
    parser.add_argument(
        "--decision-cutoff-hour",
        type=int,
        default=15,
        help="local cutoff hour used to reject late snapshots (default: 15)",
    )
    parser.add_argument(
        "--cutoff-grace-minutes",
        type=int,
        default=15,
        help="minutes after the cutoff accepted for scheduler latency (default: 15)",
    )
    parser.add_argument(
        "--no-decision-cutoff",
        action="store_true",
        help="disable the local decision-cutoff filter for audit",
    )
    parser.add_argument(
        "--forward-lock",
        type=Path,
        default=None,
        help="freeze model versions/SHAs and cutoff from a forward manifest",
    )
    parser.add_argument(
        "--aggregate",
        action="store_true",
        help="also aggregate metrics by model version (primary/secondary)",
    )
    parser.add_argument(
        "--reliability",
        action="store_true",
        help="print the reliability table for each aggregate version",
    )
    parser.add_argument(
        "--reliability-bins",
        type=int,
        default=10,
        help="number of calibration bins in JSON and --reliability (default: 10)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit one machine-readable JSON report instead of text lines",
    )
    args = parser.parse_args()
    if args.start is not None and args.start > args.end:
        parser.error("--start must be on or before --end")
    if not 0 <= args.decision_cutoff_hour <= 23:
        parser.error("--decision-cutoff-hour must be in 0..23")
    if args.cutoff_grace_minutes < 0:
        parser.error("--cutoff-grace-minutes must be non-negative")
    if args.reliability_bins < 1:
        parser.error("--reliability-bins must be positive")
    if args.reliability and not args.aggregate:
        parser.error("--reliability requires --aggregate")
    lock = None
    if args.forward_lock is not None:
        if args.include_unregistered:
            parser.error("--forward-lock cannot be combined with --include-unregistered")
        try:
            lock = _load_forward_lock(args.forward_lock)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            parser.error(str(exc))
        lock_start = date.fromisoformat(str(lock["forward_start"]))
        if lock_start < FORWARD_TEST_START:
            parser.error("forward lock starts before the blind split")
        if args.start is None or args.start < lock_start:
            args.start = lock_start
        if args.decision_cutoff_hour != int(lock["decision_cutoff_hour"]):
            parser.error("--decision-cutoff-hour must match the forward lock")
        if args.cutoff_grace_minutes != int(lock["cutoff_grace_minutes"]):
            parser.error("--cutoff-grace-minutes must match the forward lock")
    lock_roles: dict[str, str] = {}
    if lock is not None:
        lock_roles = {
            str(model["model_version"]): str(model.get("role", "secondary"))
            for model in lock["models"]
        }
    if args.forward_only:
        if args.end < FORWARD_TEST_START:
            parser.error(f"--forward-only requires --end >= {FORWARD_TEST_START.isoformat()}")
        if args.start is None or args.start < FORWARD_TEST_START:
            args.start = FORWARD_TEST_START

    date_filter = "r.target_date <= %s"
    params: list[object] = [args.end]
    if args.start is not None:
        date_filter += " AND r.target_date >= %s"
        params.append(args.start)
    registry_join = (
        ""
        if args.include_unregistered
        else "JOIN model_versions m ON m.model_version = r.model_version"
    )

    with PostgresStore(args.dsn) as store:
        locked_versions: set[str] | None = None
        if lock is not None:
            locked_versions = {
                str(model["model_version"])
                for model in lock["models"]
            }
            registered = dict(
                store.conn.execute(
                    "SELECT model_version, artifact_sha256 FROM model_versions "
                    "WHERE model_version = ANY(%s)",
                    (sorted(locked_versions),),
                ).fetchall(),
            )
            missing = sorted(locked_versions - set(registered))
            if missing:
                print(f"forward lock version missing from registry: {missing}")
                return 1
            expected_sha = {
                str(model["model_version"]): str(model["artifact_sha256"])
                for model in lock["models"]
            }
            mismatched = sorted(
                version
                for version in locked_versions
                if registered[version] != expected_sha[version]
            )
            if mismatched:
                print(f"forward lock artifact SHA mismatch: {mismatched}")
                return 1
        rows = store.conn.execute(
            f"""
            WITH latest_labels AS (
                SELECT DISTINCT ON (station_id, date_local, statistic)
                    station_id, date_local, statistic, value, unit
                FROM settlement_labels
                WHERE source IN ('nws_cli', 'metar_routine')
                ORDER BY station_id, date_local, statistic,
                         CASE source WHEN 'nws_cli' THEN 0 ELSE 1 END,
                         computed_at DESC, revision DESC, label_id DESC
            )
            SELECT r.run_id, r.as_of, r.target_date, r.model, r.model_version, r.lead_days,
                   p.station_id, p.statistic, p.event_id, p.bracket_label,
                   p.bracket_kind, p.bracket_low, p.bracket_high, p.bracket_unit,
                   p.probability, p.market_price, p.market_price_source,
                   p.market_price_observed_at,
                   l.value, l.unit
            FROM prediction_runs r
            {registry_join}
            JOIN bracket_predictions p ON p.run_id = r.run_id
            JOIN latest_labels l
              ON l.station_id = p.station_id
             AND l.date_local = r.target_date
             AND l.statistic = p.statistic
            WHERE {date_filter}
            ORDER BY r.run_id, p.station_id, p.statistic, p.bracket_label
            """,
            params,
        ).fetchall()

    unlocked_runs: set[int] = set()
    if locked_versions is not None and rows:
        filtered = []
        for row in rows:
            if str(row[4]) in locked_versions:
                filtered.append(row)
            else:
                unlocked_runs.add(int(row[0]))
        rows = filtered

    cutoff_skipped_runs = 0
    if not args.no_decision_cutoff and rows:
        eligible = []
        all_before_cutoff = {int(row[0]) for row in rows}
        for row in rows:
            cutoff = station_decision_cutoff(
                row[2],
                str(row[6]),
                cutoff_hour=args.decision_cutoff_hour,
                grace_minutes=args.cutoff_grace_minutes,
            )
            if row[1] <= cutoff:
                eligible.append(row)
        rows = eligible
        cutoff_skipped_runs = len(all_before_cutoff - {int(row[0]) for row in rows})

    if not rows:
        if args.json:
            _print_json(
                {
                    "status": "no_settled_predictions",
                    "start": None if args.start is None else args.start.isoformat(),
                    "end": args.end.isoformat(),
                    "runs": [],
                    "aggregate": [],
                    "skipped": {"unit_mismatches": 0, "converted_units": 0, "incomplete_groups": 0},
                },
            )
        else:
            print(f"no settled bracket predictions through {args.end}")
        return 0

    all_run_ids = {int(row[0]) for row in rows}
    if args.all_runs:
        skipped_snapshot_runs = 0
    else:
        selected = select_latest_runs(
            (int(row[0]), row[1], str(row[4]), row[2], int(row[5]), str(row[6]))
            for row in rows
        )
        skipped_snapshot_runs = len(all_run_ids - set(selected.values()))
        rows = [
            row
            for row in rows
            if selected.get((str(row[4]), row[2], int(row[5]), str(row[6])))
            == int(row[0])
        ]

    run_meta: dict[int, tuple[date, str, str, int, str]] = {}
    groups: dict[tuple[int, str, str, str], list[ScoredBracket]] = defaultdict(list)
    converted_units = 0
    units_by_group: dict[tuple[int, str, str, str], set[Unit]] = defaultdict(set)
    for row in rows:
        (
            run_id,
            _as_of,
            target_date,
            model,
            model_version,
            lead_days,
            station_id,
            statistic,
            event_id,
            bracket_label,
            bracket_kind,
            bracket_low,
            bracket_high,
            bracket_unit,
            probability,
            market_price,
            market_source,
            market_observed_at,
            label_value,
            label_unit,
        ) = row
        bracket = Bracket(
            label=bracket_label,
            kind=BracketKind(bracket_kind),
            low=bracket_low,
            high=bracket_high,
            unit=Unit(bracket_unit),
        )
        label = Decimal(label_value)
        if label_unit != bracket_unit:
            label = convert_temperature(label, Unit(label_unit), bracket.unit)
            converted_units += 1
        outcome = bracket_contains(bracket, label)
        run_meta[int(run_id)] = (
            target_date,
            model,
            model_version,
            int(lead_days),
            str(station_id),
        )
        group_key = (
            int(run_id),
            station_id,
            statistic,
            event_id or f"{station_id}:{statistic}",
        )
        units_by_group[group_key].add(bracket.unit)
        groups[group_key].append(
            ScoredBracket(
                group=str(group_key),
                label=bracket_label,
                probability=float(probability),
                outcome=outcome,
                market_price=None if market_price is None else float(market_price),
                market_source=market_source,
                market_observed_at=market_observed_at,
                station=str(station_id),
            )
        )

    by_run: dict[int, list[ScoredBracket]] = defaultdict(list)
    ladders_by_version_station: dict[str, dict[str, int]] = defaultdict(
        lambda: defaultdict(int),
    )
    skipped_groups = 0
    for group_key, group_rows in groups.items():
        if len(units_by_group[group_key]) != 1:
            skipped_groups += 1
            continue
        if sum(row.outcome for row in group_rows) != 1:
            skipped_groups += 1
            continue
        by_run[group_key[0]].extend(group_rows)
        version = run_meta[group_key[0]][2]
        ladders_by_version_station[version][str(group_key[1])] += 1

    if not by_run:
        if args.json:
            _print_json(
                {
                    "status": "no_complete_ladders",
                    "start": None if args.start is None else args.start.isoformat(),
                    "end": args.end.isoformat(),
                    "runs": [],
                    "aggregate": [],
                    "skipped": {
                        "unit_mismatches": 0,
                        "converted_units": converted_units,
                        "incomplete_groups": skipped_groups,
                        "snapshot_runs": skipped_snapshot_runs,
                        "cutoff_runs": cutoff_skipped_runs,
                        "unlocked_runs": len(unlocked_runs),
                    },
                },
            )
        else:
            print(
                f"no complete settled ladders through {args.end} "
                f"(converted_units={converted_units} incomplete_groups={skipped_groups})",
            )
        return 0

    run_records = []
    for run_id in sorted(by_run):
        target_date, model, model_version, lead_days, station_id = run_meta[run_id]
        metrics = summarize_predictions(by_run[run_id])
        role = lock_roles.get(model_version, "-")
        run_records.append(
            {
                "run_id": run_id,
                "target_date": target_date.isoformat(),
                "station_id": station_id,
                "model": model,
                "model_version": model_version,
                "role": role,
                "lead_days": lead_days,
                "metrics": _clean_metrics(metrics),
            },
        )
        if not args.json:
            print(
                f"run={run_id} target={target_date} station={station_id} model={model} "
                f"version={model_version} role={role} lead={lead_days} {_format(metrics)}",
            )
    aggregate_records = []
    if args.aggregate:
        by_version: dict[str, list[ScoredBracket]] = defaultdict(list)
        for run_id, run_rows in by_run.items():
            by_version[run_meta[run_id][2]].extend(run_rows)
        for model_version in sorted(by_version):
            metrics = summarize_predictions(by_version[model_version])
            role = lock_roles.get(model_version, "-")
            reliability = reliability_bins(
                by_version[model_version],
                bins=args.reliability_bins,
            )
            stations = summarize_stations(
                by_version[model_version],
                n_ladders=ladders_by_version_station.get(model_version, {}),
            )
            aggregate_records.append(
                {
                    "model_version": model_version,
                    "role": role,
                    "metrics": _clean_metrics(metrics),
                    "reliability": [
                        {
                            "lower": item.lower,
                            "upper": item.upper,
                            "n": item.count,
                            "mean_probability": item.mean_probability,
                            "observed_rate": item.observed_rate,
                        }
                        for item in reliability
                    ],
                    "stations": [score.as_record() for score in stations],
                },
            )
            if not args.json:
                print(f"aggregate version={model_version} role={role} {_format(metrics)}")
                if args.reliability:
                    print("  lower upper n mean_p observed")
                    for item in reliability:
                        print(
                            f"  {item.lower:.2f} {item.upper:.2f} {item.count} "
                            f"{item.mean_probability:.4f} {item.observed_rate:.4f}",
                        )
                for score in stations:
                    print(_format_station(score))
    skipped = {
        "unit_mismatches": 0,
        "converted_units": converted_units,
        "incomplete_groups": skipped_groups,
        "snapshot_runs": skipped_snapshot_runs,
        "cutoff_runs": cutoff_skipped_runs,
        "unlocked_runs": len(unlocked_runs),
    }
    if args.json:
        _print_json(
            {
                "status": "ok",
                "start": None if args.start is None else args.start.isoformat(),
                "end": args.end.isoformat(),
                "runs": run_records,
                "aggregate": aggregate_records,
                "skipped": skipped,
            },
        )
    else:
        print(
            f"skipped converted_units={converted_units} incomplete_groups={skipped_groups} "
            f"snapshot_runs={skipped_snapshot_runs} cutoff_runs={cutoff_skipped_runs} "
            f"unlocked_runs={len(unlocked_runs)}",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
