#!/usr/bin/env python
"""Run the locked forward evaluator, persist its report, and record health."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from polyweather.domain.settlement import day_bounds_utc
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_LOCK = ROOT / "docs" / "forward-lock-2026-12-06.json"
DEFAULT_REPORT = ROOT / "artifacts" / "forward" / "latest.json"
CONFIRMATION_WINDOW = timedelta(hours=2)


def _report_destination(path: Path, status: str) -> Path:
    """Keep the last successful snapshot when a run is degraded.

    The scheduler may run before the newest settlement labels exist. Writing
    that degraded payload over ``latest.json`` would hide the last valid gate
    snapshot, so degraded runs go to ``latest.degraded.json`` once a
    successful artifact exists.
    """
    if status == "ok" or not path.exists():
        return path
    return path.with_name(f"{path.stem}.degraded{path.suffix}")


def latest_complete_target(now: datetime) -> date:
    """Latest settlement date complete in every shortlist timezone.

    A U.S. local day can close as late as 08:00 UTC the following date. Using
    UTC yesterday would make the scorer demand a label before the Pacific day
    has ended and report a false degradation.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return min(
        now.astimezone(ZoneInfo(station.timezone)).date() - timedelta(days=1)
        for station in initial_stations()
    )


def _evaluate(dsn: str, lock: Path) -> dict[str, object]:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "evaluate_predictions.py"),
        "--forward-only",
        "--forward-lock",
        str(lock),
        "--aggregate",
        "--json",
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": dsn},
        text=True,
        capture_output=True,
        check=False,
    )
    if result.stderr.strip():
        print(result.stderr.rstrip(), file=sys.stderr)
    if result.returncode != 0:
        raise RuntimeError(
            f"evaluate_predictions exited {result.returncode}: {result.stdout.strip()}",
        )
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise ValueError("evaluator did not emit a JSON object")
    return payload


def _confirmed_station_ids(dsn: str, target: date) -> set[str]:
    """Stations with a routine METAR after their local day closes.

    A label can be computed from observations inside the local day before the
    IEM archive has caught up with the first routine report of the next day.
    That label is provisional; require the post-close report before treating
    the station's pair as scoreable. The live AWC feed confirms the watermark
    earlier than IEM and is accepted here.
    """
    confirmed: set[str] = set()
    with PostgresStore(dsn) as store:
        for station in initial_stations():
            _, end = day_bounds_utc(target, station.timezone)
            row = store.conn.execute(
                """
                SELECT 1
                FROM metar_reports
                WHERE station_icao = %s
                  AND source IN ('aviationweather', 'iem_asos')
                  AND observed_at_utc >= %s
                  AND observed_at_utc < %s
                  AND lower(report_type::text) <> 'speci'
                  AND temp_c IS NOT NULL
                LIMIT 1
                """,
                (station.icao, end, end + CONFIRMATION_WINDOW),
            ).fetchone()
            if row is not None:
                confirmed.add(station.station_id)
    return confirmed


def _missing_label_pairs(dsn: str, target: date) -> list[tuple[str, str]]:
    expected = {
        (station.station_id, statistic)
        for station in initial_stations()
        for statistic in ("highest", "lowest")
    }
    with PostgresStore(dsn) as store:
        rows = store.conn.execute(
            """
            SELECT DISTINCT ON (station_id, date_local, statistic)
                station_id, statistic
            FROM settlement_labels
            WHERE date_local = %s
              AND source IN ('nws_cli', 'metar_routine')
            ORDER BY station_id, date_local, statistic,
                     CASE source WHEN 'nws_cli' THEN 0 ELSE 1 END,
                     computed_at DESC, revision DESC, label_id DESC
            """,
            (target,),
        ).fetchall()
    found = {(str(row[0]), str(row[1])) for row in rows}
    confirmed = _confirmed_station_ids(dsn, target)
    missing = expected - found
    missing.update(pair for pair in expected - missing if pair[0] not in confirmed)
    return sorted(missing)


def _lock_forward_start(lock: Path) -> date | None:
    """Return the active epoch start from a lock manifest, if present."""
    payload = json.loads(lock.read_text())
    if not isinstance(payload, dict):
        raise ValueError("forward lock must be a JSON object")
    raw = payload.get("forward_start")
    return date.fromisoformat(str(raw)) if raw else None


def _primary_run_ids_for_target(
    dsn: str,
    target: date,
    lock: Path,
) -> set[int]:
    """Return primary run ids for ``target`` from the locked model version.

    The evaluator only emits runs it can score, so its ``runs`` list may still
    be for the previous complete target. Missing-prediction coverage must use
    the required target's runs, not those run ids.
    """
    try:
        lock_data = json.loads(lock.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    model_version = lock_data.get("primary_model_version")
    if not isinstance(model_version, str) or not model_version:
        return set()
    with PostgresStore(dsn) as store:
        rows = store.conn.execute(
            """
            SELECT run_id
            FROM prediction_runs
            WHERE target_date = %s AND model_version = %s
            """,
            (target, model_version),
        ).fetchall()
    return {int(row[0]) for row in rows}


def _missing_prediction_pairs(
    dsn: str,
    target: date,
    run_ids: set[int],
) -> list[tuple[str, str]]:
    expected = {
        (station.station_id, statistic)
        for station in initial_stations()
        for statistic in ("highest", "lowest")
    }
    if not run_ids:
        return sorted(expected)
    with PostgresStore(dsn) as store:
        rows = store.conn.execute(
            """
            SELECT DISTINCT p.station_id, p.statistic
            FROM prediction_runs r
            JOIN bracket_predictions p ON p.run_id = r.run_id
            WHERE r.target_date = %s
              AND r.run_id = ANY(%s)
            """,
            (target, sorted(run_ids)),
        ).fetchall()
    found = {(str(row[0]), str(row[1])) for row in rows}
    return sorted(expected - found)


def _status(
    payload: dict[str, object],
    *,
    required_target: date | None,
    labels_complete: bool = True,
    predictions_complete: bool = True,
) -> str:
    if not labels_complete or not predictions_complete:
        return "degraded"
    if required_target is None:
        return (
            "ok"
            if payload.get("status") in {"ok", "no_settled_predictions"}
            else "degraded"
        )
    if payload.get("status") != "ok":
        return "degraded"
    runs = payload.get("runs")
    aggregate = payload.get("aggregate")
    if not isinstance(runs, list) or not isinstance(aggregate, list):
        return "degraded"
    primary_runs = [
        run
        for run in runs
        if isinstance(run, dict) and run.get("role") == "primary"
    ]
    if not primary_runs:
        return "degraded"
    targets = [
        date.fromisoformat(str(run["target_date"]))
        for run in primary_runs
        if run.get("target_date")
    ]
    if not targets or max(targets) < required_target:
        return "degraded"
    primary_aggregate = [
        entry
        for entry in aggregate
        if isinstance(entry, dict)
        and entry.get("role") == "primary"
        and isinstance(entry.get("metrics"), dict)
        and float(entry["metrics"].get("n", 0)) > 0
    ]
    return "ok" if primary_aggregate else "degraded"


def _record_health(dsn: str, *, source: str, status: str, now: datetime) -> None:
    with PostgresStore(dsn) as store:
        last_ts = now
        if status != "ok":
            row = store.conn.execute(
                "SELECT last_ts FROM data_health WHERE source = %s",
                (source,),
            ).fetchone()
            last_ts = row[0] if row else None
        store.record_health(source, last_ts=last_ts, status=status, lag_s=None)
        store.commit()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--json-out", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--required-target",
        type=date.fromisoformat,
        default=None,
        help="latest primary target that must be scored (default: latest complete local day)",
    )
    args = parser.parse_args()

    try:
        lock_start = _lock_forward_start(args.lock)
        payload = _evaluate(args.dsn, args.lock)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"forward score failed: {exc}", file=sys.stderr)
        if not args.dry_run:
            _record_health(
                args.dsn,
                source="forward_score",
                status="degraded",
                now=datetime.now(UTC),
            )
        return 1

    latest_target = latest_complete_target(datetime.now(UTC))
    required_target = args.required_target
    if required_target is None:
        required_target = (
            latest_target
            if lock_start is None or latest_target >= lock_start
            else None
        )

    required_run_ids: set[int] = set()
    if required_target is not None:
        required_run_ids = _primary_run_ids_for_target(
            args.dsn, required_target, args.lock
        )
        if not required_run_ids:
            required_run_ids = {
                int(run["run_id"])
                for run in payload.get("runs", [])
                if isinstance(run, dict)
                and run.get("role") == "primary"
                and run.get("target_date") == required_target.isoformat()
                and run.get("run_id") is not None
            }
    missing_labels = (
        _missing_label_pairs(args.dsn, required_target)
        if required_target is not None
        else []
    )
    missing_predictions = (
        _missing_prediction_pairs(args.dsn, required_target, required_run_ids)
        if required_target is not None
        else []
    )
    status = _status(
        payload,
        required_target=required_target,
        labels_complete=not missing_labels,
        predictions_complete=not missing_predictions,
    )
    payload["evaluator_status"] = payload.get("status")
    payload["status"] = status
    payload["required_target"] = (
        required_target.isoformat() if required_target is not None else None
    )
    payload["scored_at"] = datetime.now(UTC).isoformat()
    print(
        f"forward_score status={status} required_target={required_target} "
        f"missing_label_pairs={len(missing_labels)} "
        f"missing_prediction_pairs={len(missing_predictions)} "
        f"runs={len(payload.get('runs', []))} "
        f"aggregate={len(payload.get('aggregate', []))}",
    )
    if args.dry_run:
        return 0 if status == "ok" else 1

    report_path = _report_destination(args.json_out, status)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
    )
    _record_health(
        args.dsn,
        source="forward_score",
        status=status,
        now=datetime.now(UTC),
    )
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
