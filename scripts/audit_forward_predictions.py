#!/usr/bin/env python
"""Audit forward prediction ladders before they are scored against labels.

Checks only the snapshots the scorer would use: registered locked versions,
the station-local decision cutoff, and (by default) the latest snapshot per
model/target/lead/station. Each selected ladder must have unique labels and a
probability sum within 0.01 of one, and the primary lock version must cover all
shortlist stations. No label values are read.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from polyweather.domain.stations import initial_stations
from polyweather.models.evaluation import FORWARD_TEST_START, station_decision_cutoff
from polyweather.models.prediction_eval import select_latest_runs
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_LOCK = Path("docs/forward-lock-2026-12-06.json")
PROBABILITY_TOLERANCE = Decimal("0.01")
PRIMARY_STATISTICS = ("highest", "lowest")


def _date(value: str) -> date:
    return date.fromisoformat(value)


def missing_statistics(
    coverage: set[tuple[str, str, str]],
    target_date: str,
    station_id: str,
    *,
    statistics: tuple[str, ...] = PRIMARY_STATISTICS,
) -> tuple[str, ...]:
    """Return missing statistics for one primary station/target pair."""
    return tuple(
        statistic
        for statistic in statistics
        if (target_date, station_id, statistic) not in coverage
    )


def _load_lock(path: Path | None) -> dict[str, object]:
    if path is None:
        return {}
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


def _record_health(dsn: str, status: str, now: datetime) -> None:
    with PostgresStore(dsn) as store:
        last_ts = now
        if status != "ok":
            row = store.conn.execute(
                "SELECT last_ts FROM data_health WHERE source = 'forward_audit'",
            ).fetchone()
            last_ts = None if row is None else row[0]
        store.record_health("forward_audit", last_ts=last_ts, status=status)
        store.commit()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--start",
        type=_date,
        default=None,
        help="first target date (default: the lock's forward_start)",
    )
    parser.add_argument("--end", type=_date, default=date.today())
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument(
        "--all-runs",
        action="store_true",
        help="audit every eligible snapshot instead of the latest per model/target/lead/station",
    )
    parser.add_argument(
        "--no-decision-cutoff",
        action="store_true",
        help="disable the station-local cutoff for audit",
    )
    parser.add_argument(
        "--now",
        type=datetime.fromisoformat,
        default=None,
        help="evaluate cutoffs at this aware ISO timestamp (default: current UTC)",
    )
    parser.add_argument(
        "--record-health",
        action="store_true",
        help="write data_health.forward_audit (ok or degraded)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    now = args.now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    try:
        lock = _load_lock(args.lock)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if args.record_health:
            _record_health(args.dsn, "degraded", now)
        parser.error(str(exc))
    if args.start is None:
        raw_start = lock.get("forward_start")
        args.start = _date(str(raw_start)) if raw_start else FORWARD_TEST_START
        # A freshly registered epoch may start tomorrow: audit its empty first
        # day instead of failing every run until the UTC date catches up.
        args.end = max(args.end, args.start)
    if args.start < FORWARD_TEST_START:
        parser.error(f"--start must be >= {FORWARD_TEST_START.isoformat()}")
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    primary = str(lock.get("primary_model_version") or "") or None
    cutoff_hour = int(lock.get("decision_cutoff_hour", 15))
    grace_minutes = int(lock.get("cutoff_grace_minutes", 15))
    locked_versions = {
        str(model["model_version"])
        for model in lock.get("models", [])
        if isinstance(model, dict) and model.get("model_version")
    }
    expected_sha = {
        str(model["model_version"]): str(model.get("artifact_sha256", ""))
        for model in lock.get("models", [])
        if isinstance(model, dict) and model.get("model_version")
    }

    params: list[object] = [args.start, args.end]
    version_filter = ""
    if locked_versions:
        version_filter = " AND r.model_version = ANY(%s)"
        params.append(sorted(locked_versions))
    with PostgresStore(args.dsn) as store:
        if locked_versions:
            registered = dict(
                store.conn.execute(
                    "SELECT model_version, artifact_sha256 FROM model_versions "
                    "WHERE model_version = ANY(%s)",
                    (sorted(locked_versions),),
                ).fetchall(),
            )
            missing = sorted(locked_versions - set(registered))
            mismatched = sorted(
                version
                for version, digest in expected_sha.items()
                if registered.get(version) != digest
            )
            if missing or mismatched:
                print(
                    f"forward lock registry mismatch missing={missing} "
                    f"sha_mismatch={mismatched}",
                )
                return 1
        rows = store.conn.execute(
            f"""
            SELECT r.run_id, r.as_of, r.target_date, r.model_version, r.lead_days,
                   p.station_id, p.statistic, p.event_id,
                   p.bracket_label, p.probability
            FROM prediction_runs r
            JOIN model_versions m ON m.model_version = r.model_version
            JOIN bracket_predictions p ON p.run_id = r.run_id
            WHERE r.target_date >= %s AND r.target_date <= %s
              {version_filter}
            ORDER BY r.target_date, r.model_version, r.run_id, p.station_id,
                     p.statistic, p.bracket_label
            """,
            params,
        ).fetchall()

    late_runs: set[int] = set()
    if not args.no_decision_cutoff:
        eligible = []
        for row in rows:
            cutoff = station_decision_cutoff(
                row[2],
                str(row[5]),
                cutoff_hour=cutoff_hour,
                grace_minutes=grace_minutes,
            )
            if row[1] <= cutoff:
                eligible.append(row)
            else:
                late_runs.add(int(row[0]))
        rows = eligible

    snapshot_runs = 0
    if not args.all_runs:
        all_run_ids = {int(row[0]) for row in rows}
        selected = select_latest_runs(
            (int(row[0]), row[1], str(row[3]), row[2], int(row[4]), str(row[5]))
            for row in rows
        )
        rows = [
            row
            for row in rows
            if selected.get((str(row[3]), row[2], int(row[4]), str(row[5]))) == int(row[0])
        ]
        snapshot_runs = len(all_run_ids - {int(row[0]) for row in rows})

    ladders: dict[
        tuple[date, str, int, str, str, str],
        list[tuple[str, Decimal]],
    ] = defaultdict(list)
    for (
        run_id,
        _as_of,
        target_date,
        model_version,
        _lead_days,
        station_id,
        statistic,
        event_id,
        label,
        probability,
    ) in rows:
        ladders[
            (
                target_date,
                str(model_version),
                int(run_id),
                str(station_id),
                str(statistic),
                str(event_id or f"{station_id}:{statistic}"),
            )
        ].append((str(label), Decimal(probability)))

    records = []
    invalid = 0
    for (
        target_date,
        model_version,
        run_id,
        station_id,
        statistic,
        event_key,
    ), brackets in ladders.items():
        labels = [label for label, _ in brackets]
        total = sum((probability for _, probability in brackets), Decimal("0"))
        issues = []
        if len(labels) != len(set(labels)):
            issues.append("duplicate_labels")
        if abs(total - Decimal("1")) > PROBABILITY_TOLERANCE:
            issues.append(f"sum={total:.6f}")
        records.append(
            {
                "target_date": target_date.isoformat(),
                "model_version": model_version,
                "run_id": run_id,
                "station_id": station_id,
                "statistic": statistic,
                "event_key": event_key,
                "brackets": len(brackets),
                "probability_sum": float(total),
                "issues": issues,
            },
        )
        invalid += int(bool(issues))

    expected_stations = {station.station_id for station in initial_stations()}
    primary_coverage: set[tuple[str, str, str]] = set()
    for record in records:
        if record["model_version"] == primary:
            primary_coverage.add(
                (record["target_date"], record["station_id"], record["statistic"]),
            )
    missing_primary = []
    missing_primary_pairs = []
    if primary is not None:
        target_count = (args.end - args.start).days + 1
        for offset in range(target_count):
            parsed_date = args.start + timedelta(days=offset)
            target_date = parsed_date.isoformat()
            missing = []
            for station in sorted(expected_stations):
                cutoff = station_decision_cutoff(
                    parsed_date,
                    station,
                    cutoff_hour=cutoff_hour,
                    grace_minutes=grace_minutes,
                )
                if now < cutoff:
                    continue
                missing_stats = missing_statistics(
                    primary_coverage,
                    target_date,
                    station,
                )
                if missing_stats:
                    missing.append(station)
                    missing_primary_pairs.extend(
                        {
                            "target_date": target_date,
                            "model_version": primary,
                            "station_id": station,
                            "statistic": statistic,
                        }
                        for statistic in missing_stats
                    )
            if missing:
                missing_primary.append(
                    {
                        "target_date": target_date,
                        "model_version": primary,
                        "missing": missing,
                    },
                )

    status = "ok" if invalid == 0 and not missing_primary else "degraded"
    if args.record_health:
        _record_health(args.dsn, status, now)

    payload = {
        "status": status,
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "primary_model_version": primary,
        "cutoff_hour": cutoff_hour,
        "cutoff_grace_minutes": grace_minutes,
        "evaluated_at": now.isoformat(),
        "ladders": records,
        "invalid_ladders": invalid,
        "late_runs": len(late_runs),
        "snapshot_runs": snapshot_runs,
        "missing_primary_stations": missing_primary,
        "missing_primary_pairs": missing_primary_pairs,
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(
            f"forward target={args.start}..{args.end} ladders={len(records)} "
            f"invalid={invalid} primary={primary} late_runs={len(late_runs)} "
            f"snapshot_runs={snapshot_runs}",
        )
        for missing in missing_primary:
            print(
                f"MISSING target={missing['target_date']} "
                f"version={missing['model_version']} stations={missing['missing']}",
            )
        for pair in missing_primary_pairs:
            print(
                f"MISSING_PAIR target={pair['target_date']} "
                f"version={pair['model_version']} station={pair['station_id']} "
                f"statistic={pair['statistic']}",
            )
        for record in records:
            if record["issues"]:
                print(
                    f"INVALID target={record['target_date']} version={record['model_version']} "
                    f"run={record['run_id']} station={record['station_id']} "
                    f"brackets={record['brackets']} sum={record['probability_sum']:.6f} "
                    f"issues={','.join(record['issues'])}",
                )
    return 0 if invalid == 0 and not missing_primary else 1


if __name__ == "__main__":
    raise SystemExit(main())
