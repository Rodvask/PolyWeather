#!/usr/bin/env python
"""Run the daily shadow cycle on a UTC schedule.

The scheduler is intentionally thin: it waits for the configured UTC time,
takes a Postgres advisory lock, invokes ``scripts/shadow_cycle.py`` as a
subprocess, and records the result in ``data_health``. A day with decisions but
no daily report artifact is retried, so a failed report run is not skipped. It
never places orders.

One-shot mode is suitable for cron; daemon mode is suitable for a small
service. Run-at defaults to 12:00 UTC so the station-local previous day is
complete for all shortlist stations before labels are refreshed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg

from polyweather.ops.scheduler import missed_daily_run, next_daily_run, parse_daily_time
from polyweather.ops.shadow_report import shadow_report_path
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
LOCK_NAME = "polyweather-shadow-daily"
HEALTH_SOURCE = "shadow_scheduler"

log = logging.getLogger("shadow_scheduler")


def _acquire_lock(dsn: str) -> psycopg.Connection | None:
    """Try to take the session advisory lock; return the held connection."""
    try:
        conn = psycopg.connect(dsn, autocommit=True)
    except psycopg.Error:
        log.exception("cannot connect to Postgres to acquire scheduler lock")
        return None
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtext(%s))",
        (LOCK_NAME,),
    ).fetchone()
    if not row or not row[0]:
        conn.close()
        log.warning("another shadow scheduler holds the advisory lock; skipping")
        return None
    return conn


def _release_lock(conn: psycopg.Connection) -> None:
    try:
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (LOCK_NAME,))
    finally:
        conn.close()


def _record_health(dsn: str, *, status: str, last_ts: datetime | None) -> None:
    """Upsert scheduler health without masking its last successful run."""
    try:
        with PostgresStore(dsn) as store:
            if status != "ok":
                row = store.conn.execute(
                    "SELECT last_ts FROM data_health WHERE source = %s",
                    (HEALTH_SOURCE,),
                ).fetchone()
                if row:
                    last_ts = row[0]
            store.record_health(HEALTH_SOURCE, last_ts=last_ts, status=status)
            store.commit()
    except Exception:
        log.exception("cannot record scheduler health")


def _last_success(dsn: str) -> datetime | None:
    """Return the last recorded scheduler timestamp, if the DB is reachable."""
    try:
        with PostgresStore(dsn) as store:
            row = store.conn.execute(
                "SELECT last_ts FROM data_health WHERE source = %s",
                (HEALTH_SOURCE,),
            ).fetchone()
        return row[0] if row else None
    except Exception:
        log.exception("cannot read scheduler health; treating today as missed")
        return None


def _succeeded_on(dsn: str, target_date: date) -> bool:
    """Return whether a scheduler cycle already completed for this UTC date."""
    last_success = _last_success(dsn)
    if last_success is None:
        return False
    if last_success.tzinfo is None:
        last_success = last_success.replace(tzinfo=UTC)
    return last_success.astimezone(UTC).date() == target_date


def _report_complete(path: Path, expected_end: date) -> bool:
    """Return whether the report is readable and covers the expected horizon."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    return isinstance(payload, dict) and payload.get("end") == expected_end.isoformat()


def _has_shadow_decisions_on(dsn: str, run_date: date) -> bool:
    """Return whether ensemble shadow decisions exist for this UTC date.

    A prediction run alone is not proof that the shadow cycle completed: a
    manual ``daily_refresh``, an intraday nowcast run, or a cycle that stopped
    before ``shadow_fills`` can all create runs without filling them. Only
    ensemble shadow decisions mean the daily cycle reached its fill stage.
    """
    start = datetime.combine(run_date, datetime.min.time(), UTC)
    end = start + timedelta(days=1)
    try:
        with PostgresStore(dsn) as store:
            row = store.conn.execute(
                """
                SELECT 1
                FROM prediction_runs r
                JOIN shadow_decisions d ON d.run_id = r.run_id
                WHERE r.model = 'ensemble'
                  AND r.as_of >= %s AND r.as_of < %s
                LIMIT 1
                """,
                (start, end),
            ).fetchone()
        return row is not None
    except Exception:
        log.exception("cannot check existing shadow decisions for %s", run_date)
        return False


def _cycle_command(
    *,
    target_date: date,
    horizon: int,
    statistics: str,
) -> list[str]:
    return [
        sys.executable,
        str(ROOT / "scripts" / "shadow_cycle.py"),
        "--date",
        target_date.isoformat(),
        "--horizon",
        str(horizon),
        "--statistics",
        statistics,
        "--calibration-candidates",
    ]


def _run_cycle(
    *,
    dsn: str,
    target_date: date,
    horizon: int,
    statistics: str,
    cycle_timeout: float,
) -> bool:
    command = _cycle_command(
        target_date=target_date,
        horizon=horizon,
        statistics=statistics,
    )
    log.info("running shadow cycle: %s", " ".join(command))
    env = {**os.environ, "DATABASE_URL": dsn}
    try:
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=cycle_timeout or None,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.error("shadow cycle timed out after %.0f seconds", cycle_timeout)
        return False
    if result.stdout.strip():
        log.info("shadow_cycle stdout:\n%s", result.stdout.rstrip())
    if result.stderr.strip():
        log.warning("shadow_cycle stderr:\n%s", result.stderr.rstrip())
    if result.returncode != 0:
        log.error("shadow cycle failed with exit code %s", result.returncode)
        return False
    log.info("shadow cycle completed for target=%s", target_date)
    return True


def _execute(
    *,
    dsn: str,
    target_date: date | None,
    horizon: int,
    statistics: str,
    cycle_timeout: float,
    force: bool = False,
) -> bool:
    lock = _acquire_lock(dsn)
    if lock is None:
        return False
    succeeded = False
    try:
        resolved_date = target_date or datetime.now(UTC).date()
        if not force and _succeeded_on(dsn, resolved_date):
            log.info("shadow cycle already succeeded for %s; skipping", resolved_date)
            return True
        if not force and target_date is None and _has_shadow_decisions_on(
            dsn, resolved_date
        ):
            report_path = shadow_report_path(resolved_date, ROOT)
            expected_end = resolved_date + timedelta(days=horizon - 1)
            if _report_complete(report_path, expected_end):
                log.info(
                    "ensemble shadow decisions and report already exist today; "
                    "skipping"
                )
                _record_health(dsn, status="ok", last_ts=datetime.now(UTC))
                return True
            log.warning(
                "ensemble shadow decisions exist but %s is missing or does not "
                "cover %s; rerunning",
                report_path,
                expected_end,
            )
        succeeded = _run_cycle(
            dsn=dsn,
            target_date=resolved_date,
            horizon=horizon,
            statistics=statistics,
            cycle_timeout=cycle_timeout,
        )
    finally:
        _release_lock(lock)
    _record_health(
        dsn,
        status="ok" if succeeded else "error",
        last_ts=datetime.now(UTC) if succeeded else None,
    )
    return succeeded


def _install_stop_handlers(stop: threading.Event) -> None:
    def _stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--at",
        default="12:00",
        help="daily UTC start time, HH:MM (default: 12:00)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="run one cycle immediately instead of waiting for --at",
    )
    parser.add_argument(
        "--no-catch-up",
        dest="catch_up",
        action="store_false",
        help="wait for the next --at instead of running a missed cycle on startup",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="with --once, run even if today's cycle already succeeded",
    )
    parser.add_argument("--date", type=date.fromisoformat, default=None)
    parser.add_argument("--horizon", type=int, default=2)
    parser.add_argument("--statistics", default="highest")
    parser.add_argument(
        "--cycle-timeout",
        type=float,
        default=3600.0,
        help="subprocess timeout in seconds; 0 disables it",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.horizon < 1 or args.horizon > 7:
        parser.error("--horizon must be in 1..7")
    if args.cycle_timeout < 0:
        parser.error("--cycle-timeout must be non-negative")
    if args.date is not None and not args.once:
        parser.error("--date requires --once")
    if args.force and not args.once:
        parser.error("--force requires --once")
    statistics = {value.strip() for value in args.statistics.split(",") if value.strip()}
    if statistics - {"highest", "lowest"} or not statistics:
        parser.error("--statistics must contain highest and/or lowest")

    if args.dry_run:
        now = datetime.now(UTC)
        if args.once:
            target_date = args.date or now.date()
        else:
            target = next_daily_run(now, parse_daily_time(args.at))
            target_date = target.date()
            print(f"next run: {target.isoformat()}")
        command = _cycle_command(
            target_date=target_date,
            horizon=args.horizon,
            statistics=args.statistics,
        )
        print("$ " + " ".join(command))
        return 0

    if args.once:
        ok = _execute(
            dsn=args.dsn,
            target_date=args.date,
            horizon=args.horizon,
            statistics=args.statistics,
            cycle_timeout=args.cycle_timeout,
            force=args.force,
        )
        return 0 if ok else 1

    at = parse_daily_time(args.at)
    stop = threading.Event()
    _install_stop_handlers(stop)
    if args.catch_up:
        now = datetime.now(UTC)
        last_success = _last_success(args.dsn)
        if missed_daily_run(now, at, last_success):
            log.warning("today's scheduled cycle was missed; running catch-up now")
            _execute(
                dsn=args.dsn,
                target_date=None,
                horizon=args.horizon,
                statistics=args.statistics,
                cycle_timeout=args.cycle_timeout,
            )
    while not stop.is_set():
        now = datetime.now(UTC)
        target = next_daily_run(now, at)
        wait_s = max(0.0, (target - now).total_seconds())
        log.info("next shadow cycle at %s UTC (%.0f seconds)", target.isoformat(), wait_s)
        if stop.wait(wait_s):
            break
        _execute(
            dsn=args.dsn,
            target_date=None,
            horizon=args.horizon,
            statistics=args.statistics,
            cycle_timeout=args.cycle_timeout,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
