#!/usr/bin/env python
"""Run the scoped challenger report for every registered route.

The job is deliberately read-only with respect to model status: it appends
``model_evaluations`` snapshots for each ``(model_family, lead_days)`` scope and
leaves promotion to a human or a later automation gate.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import UTC, date, datetime

from polyweather.storage.postgres import PostgresStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEALTH_SOURCE = "challenger_weekly"
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _scopes(dsn: str) -> list[tuple[str, int]]:
    with PostgresStore(dsn) as store:
        rows = store.conn.execute(
            """
            SELECT model_family, NULLIF(config->>'lead_days', '')::int AS lead_days
            FROM model_versions
            WHERE config ? 'lead_days'
              AND NULLIF(config->>'lead_days', '')::int BETWEEN 1 AND 7
            GROUP BY 1, 2
            ORDER BY 1, 2
            """,
        ).fetchall()
    return [(str(family), int(lead)) for family, lead in rows]


def _record_health(dsn: str, *, status: str) -> None:
    with PostgresStore(dsn) as store:
        store.record_health(HEALTH_SOURCE, last_ts=datetime.now(UTC), status=status)
        store.commit()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 11, 10))
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--min-ladders", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.min_ladders < 1:
        parser.error("--min-ladders must be positive")

    scopes = _scopes(args.dsn)
    if not scopes:
        print("no registered routes to evaluate")
        if not args.dry_run:
            _record_health(args.dsn, status="ok")
        return 0

    child_env = {**os.environ, "DATABASE_URL": args.dsn}
    failures = 0
    for family, lead in scopes:
        command = [
            sys.executable,
            os.path.join(ROOT, "scripts", "challenger_report.py"),
            "--start",
            args.start.isoformat(),
            "--end",
            args.end.isoformat(),
            "--family",
            family,
            "--lead",
            str(lead),
            "--min-ladders",
            str(args.min_ladders),
            "--persist",
            "--json",
        ]
        print(f"scope family={family} lead={lead}")
        if args.dry_run:
            print("$ " + " ".join(command))
            continue
        result = subprocess.run(command, env=child_env, check=False)
        if result.returncode != 0:
            failures += 1
            print(f"scope failed family={family} lead={lead} code={result.returncode}")
    if not args.dry_run:
        _record_health(args.dsn, status="degraded" if failures else "ok")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
