#!/usr/bin/env python
"""Prune raw WSS L2 snapshot rows outside the retention window.

The collector stores one full-book snapshot per token per interval instead of
one row per L2 delta, so the table grows with tokens rather than with book
churn. Retention still has to cover the 24 h G1 window and uses
``received_at``, the same clock as G1 liveness, so a delayed event with an old
venue timestamp is not deleted before it has been retained for the window (the
default 30 h leaves a 6 h margin). This script defaults to a dry run: it
reports how many rows are older than the cutoff and never deletes unless
``--apply`` is passed. Overlapping cron/systemd runs take a per-table advisory
lock: the second run skips cleanly instead of deleting the same rows twice.

Example:
    .venv/bin/python scripts/prune_wss_book_updates.py --keep-hours 30
    .venv/bin/python scripts/prune_wss_book_updates.py --keep-hours 30 --apply
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from polyweather.storage.postgres import PostgresStore
from polyweather.storage.retention import prune_lock, record_prune_health

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
LOCK_NAME = "wss_book_updates"
_AGE_SQL = """
    SELECT count(*)
    FROM wss_book_updates
    WHERE received_at < %s
"""
_DELETE_SQL = """
    DELETE FROM wss_book_updates
    WHERE book_update_id IN (
        SELECT book_update_id
        FROM wss_book_updates
        WHERE received_at < %s
        ORDER BY received_at
        LIMIT %s
    )
"""


def prune(
    store: PostgresStore,
    *,
    keep_hours: float,
    batch_size: int = 50_000,
    apply: bool = False,
) -> dict[str, Any]:
    """Return a retention result; delete only when ``apply`` is true."""
    if keep_hours < 24:
        raise ValueError("keep_hours must be at least 24 to preserve the G1 window")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    cutoff = datetime.now(UTC) - timedelta(hours=keep_hours)
    if not apply:
        candidates = int(store.conn.execute(_AGE_SQL, (cutoff,)).fetchone()[0])
        return {
            "cutoff": cutoff.isoformat(),
            "keep_hours": keep_hours,
            "batch_size": batch_size,
            "applied": False,
            "candidates": candidates,
            "deleted": 0,
        }

    deleted = 0
    batches = 0
    while True:
        cursor = store.conn.execute(_DELETE_SQL, (cutoff, batch_size))
        removed = int(cursor.rowcount)
        store.conn.commit()
        deleted += removed
        batches += 1
        if removed < batch_size:
            break
    return {
        "cutoff": cutoff.isoformat(),
        "keep_hours": keep_hours,
        "batch_size": batch_size,
        "applied": True,
        "candidates": None,
        "deleted": deleted,
        "batches": batches,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--keep-hours", type=float, default=30.0)
    parser.add_argument("--batch-size", type=int, default=50_000)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="delete rows older than the cutoff (default: dry run)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()

    with PostgresStore(args.dsn) as store, prune_lock(store.conn, LOCK_NAME) as acquired:
        result = None
        if acquired:
            result = prune(
                store,
                keep_hours=args.keep_hours,
                batch_size=args.batch_size,
                apply=args.apply,
            )
            if result["applied"]:
                record_prune_health(store, "wss_book_updates")
    if result is None:
        if args.json:
            print(
                json.dumps(
                    {"locked": False, "skipped": True, "table": "wss_book_updates"},
                    indent=2,
                ),
            )
        else:
            print("skipped: another wss_book_updates retention run holds the advisory lock")
        return 0
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if result["applied"]:
        print(
            f"deleted={result['deleted']} rows older than {result['cutoff']} "
            f"(keep_hours={result['keep_hours']:g}, batches={result['batches']})"
        )
    else:
        print(
            f"would delete={result['candidates']} rows older than {result['cutoff']} "
            f"(keep_hours={result['keep_hours']:g}; pass --apply)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
