#!/usr/bin/env python
"""Prune raw WSS top-of-book quote rows outside the retention window.

``quote_ticks`` is append-only and has no natural end, so a retention policy is
required to bound database growth. Retention uses ``received_at`` for the same
reason as the L2 pruner: a delayed event with an old venue timestamp is kept
for the full window after it was received. The default is a dry run; rows are
deleted only with ``--apply``.

The 8-day default keeps the 7-day markout report complete, including its
oldest day, while stopping the raw quote table from growing without bound.
Bracket predictions, labels and aggregates are separate tables and are not
affected. Overlapping cron/systemd runs take a per-table advisory lock: the
second run skips cleanly instead of deleting the same rows twice.

Example:
    .venv/bin/python scripts/prune_quote_ticks.py --keep-days 8
    .venv/bin/python scripts/prune_quote_ticks.py --keep-days 8 --apply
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
MIN_KEEP_DAYS = 8
LOCK_NAME = "quote_ticks"
_AGE_SQL = """
    SELECT count(*)
    FROM quote_ticks
    WHERE received_at < %s
"""
_DELETE_SQL = """
    WITH old AS (
        SELECT ctid
        FROM quote_ticks
        WHERE received_at < %s
        LIMIT %s
    )
    DELETE FROM quote_ticks q
    USING old
    WHERE q.ctid = old.ctid
"""


def prune(
    store: PostgresStore,
    *,
    keep_days: float,
    batch_size: int = 100_000,
    apply: bool = False,
) -> dict[str, Any]:
    """Return a retention result; delete only when ``apply`` is true."""
    if keep_days < MIN_KEEP_DAYS:
        raise ValueError(f"keep_days must be at least {MIN_KEEP_DAYS}")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    cutoff = datetime.now(UTC) - timedelta(days=keep_days)
    if not apply:
        candidates = int(store.conn.execute(_AGE_SQL, (cutoff,)).fetchone()[0])
        return {
            "cutoff": cutoff.isoformat(),
            "keep_days": keep_days,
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
        "keep_days": keep_days,
        "batch_size": batch_size,
        "applied": True,
        "candidates": None,
        "deleted": deleted,
        "batches": batches,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--keep-days", type=float, default=8.0)
    parser.add_argument("--batch-size", type=int, default=100_000)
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
                keep_days=args.keep_days,
                batch_size=args.batch_size,
                apply=args.apply,
            )
            if result["applied"]:
                record_prune_health(store, "quote_ticks")
    if result is None:
        if args.json:
            print(
                json.dumps(
                    {"locked": False, "skipped": True, "table": "quote_ticks"},
                    indent=2,
                ),
            )
        else:
            print("skipped: another quote_ticks retention run holds the advisory lock")
        return 0
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if result["applied"]:
        print(
            f"deleted={result['deleted']} rows older than {result['cutoff']} "
            f"(keep_days={result['keep_days']:g}, batches={result['batches']})"
        )
    else:
        print(
            f"would delete={result['candidates']} rows older than {result['cutoff']} "
            f"(keep_days={result['keep_days']:g}; pass --apply)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
