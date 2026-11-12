#!/usr/bin/env python
"""Run the live collectors on independent intervals.

The loop is single-process and sequential: a slow CLOB refresh delays the next
METAR refresh but never overlaps jobs. A Postgres advisory lock prevents two
collector daemons from running against the same database. This script does not
create predictions or place orders.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
LOCK_NAME = "polyweather-collector"

log = logging.getLogger("collector_loop")


@dataclass(frozen=True, slots=True)
class CollectorJob:
    name: str
    interval_s: float
    command: list[str]


def _commands(
    *,
    book_interval: float,
    metar_interval: float,
    forecast_interval: float,
    cli_interval: float = 21_600.0,
    skip_books: bool = False,
    skip_metar: bool = False,
    skip_forecasts: bool = False,
    skip_cli: bool = False,
) -> list[CollectorJob]:
    jobs: list[CollectorJob] = []
    if not skip_books:
        jobs.append(
            CollectorJob(
                "books",
                book_interval,
                [
                    sys.executable,
                    str(ROOT / "scripts" / "collect.py"),
                    "--kind",
                    "both",
                ],
            )
        )
    if not skip_metar:
        jobs.append(
            CollectorJob(
                "metar",
                metar_interval,
                [
                    sys.executable,
                    str(ROOT / "scripts" / "collect_metar.py"),
                ],
            )
        )
    if not skip_forecasts:
        jobs.append(
            CollectorJob(
                "forecasts",
                forecast_interval,
                [
                    sys.executable,
                    str(ROOT / "scripts" / "collect_forecasts.py"),
                ],
            )
        )
    if not skip_cli:
        jobs.append(
            CollectorJob(
                "cli",
                cli_interval,
                [
                    sys.executable,
                    str(ROOT / "scripts" / "collect_cli.py"),
                ],
            )
        )
    return jobs


def _acquire_lock(dsn: str) -> psycopg.Connection | None:
    try:
        conn = psycopg.connect(dsn, autocommit=True)
    except psycopg.Error:
        log.exception("cannot connect to Postgres to acquire collector lock")
        return None
    row = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (LOCK_NAME,)).fetchone()
    if not row or not row[0]:
        conn.close()
        log.warning("another collector loop holds the advisory lock; exiting")
        return None
    return conn


def _release_lock(conn: psycopg.Connection) -> None:
    try:
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (LOCK_NAME,))
    finally:
        conn.close()


def _run_job(job: CollectorJob, *, timeout: float, env: dict[str, str]) -> bool:
    log.info("running %s: %s", job.name, " ".join(job.command))
    try:
        result = subprocess.run(
            job.command,
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout or None,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.error("%s timed out after %.0f seconds", job.name, timeout)
        return False
    if result.stdout.strip():
        log.info("%s stdout:\n%s", job.name, result.stdout.rstrip())
    if result.stderr.strip():
        log.warning("%s stderr:\n%s", job.name, result.stderr.rstrip())
    if result.returncode != 0:
        log.error("%s failed with exit code %s", job.name, result.returncode)
        return False
    return True


def _next_due(previous_due: float, interval_s: float, now: float) -> float:
    """Keep a fixed cadence and skip missed slots instead of catching up in a burst."""
    next_due = previous_due + interval_s
    if next_due <= now:
        next_due = now + interval_s
    return next_due


def _install_stop_handlers(stop: threading.Event) -> None:
    def _stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--book-interval", type=float, default=240.0)
    parser.add_argument("--metar-interval", type=float, default=60.0)
    parser.add_argument("--forecast-interval", type=float, default=21_600.0)
    parser.add_argument("--cli-interval", type=float, default=21_600.0)
    parser.add_argument("--job-timeout", type=float, default=900.0)
    parser.add_argument("--skip-books", action="store_true")
    parser.add_argument("--skip-metar", action="store_true")
    parser.add_argument("--skip-forecasts", action="store_true")
    parser.add_argument("--skip-cli", action="store_true")
    parser.add_argument("--once", action="store_true")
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
    intervals = {
        "--book-interval": args.book_interval,
        "--metar-interval": args.metar_interval,
        "--forecast-interval": args.forecast_interval,
        "--cli-interval": args.cli_interval,
    }
    for flag, value in intervals.items():
        if value <= 0:
            parser.error(f"{flag} must be positive")
    if args.job_timeout < 0:
        parser.error("--job-timeout must be non-negative")
    jobs = _commands(
        book_interval=args.book_interval,
        metar_interval=args.metar_interval,
        forecast_interval=args.forecast_interval,
        cli_interval=args.cli_interval,
        skip_books=args.skip_books,
        skip_metar=args.skip_metar,
        skip_forecasts=args.skip_forecasts,
        skip_cli=args.skip_cli,
    )
    if not jobs:
        parser.error("all collectors are disabled")
    if args.dry_run:
        for job in jobs:
            print(f"{job.name} every {job.interval_s:.0f}s: " + " ".join(job.command))
        return 0

    child_env = {**os.environ, "DATABASE_URL": args.dsn}
    lock = _acquire_lock(args.dsn)
    if lock is None:
        return 1
    stop = threading.Event()
    try:
        if args.once:
            _install_stop_handlers(stop)
            results = [_run_job(job, timeout=args.job_timeout, env=child_env) for job in jobs]
            return 0 if all(results) else 1
        _install_stop_handlers(stop)
        due = {job.name: time.monotonic() for job in jobs}
        while not stop.is_set():
            now = time.monotonic()
            runnable = [job for job in jobs if due[job.name] <= now]
            if runnable:
                for job in runnable:
                    if stop.is_set():
                        break
                    _run_job(job, timeout=args.job_timeout, env=child_env)
                    due[job.name] = _next_due(
                        due[job.name], job.interval_s, time.monotonic()
                    )
                continue
            wait_s = min(due.values()) - now
            stop.wait(max(0.1, wait_s))
    finally:
        _release_lock(lock)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
