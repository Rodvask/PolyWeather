#!/usr/bin/env python
"""Report per-token WSS L2 book-update gaps.

The heartbeat in ``data_health`` proves that the book stream is alive. This
report reads the append-only ``wss_book_updates`` table and computes both
event-time and reception-time gaps per token, which is what the G1 L2 check
needs.

Example:
    .venv/bin/python scripts/wss_book_gap_report.py --hours 1
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from polyweather.ops.gaps import gaps, summary
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def build_report(
    store: PostgresStore,
    *,
    hours: float,
    warmup_minutes: float = 0.0,
    min_updates: int = 1,
    include_inactive: bool = False,
) -> dict[str, Any]:
    if hours <= 0:
        raise ValueError("hours must be positive")
    if min_updates < 1:
        raise ValueError("min_updates must be at least 1")
    since = datetime.now(UTC) - timedelta(hours=hours)
    if include_inactive:
        sql = """
            SELECT token_id, observed_at, received_at
            FROM wss_book_updates
            WHERE received_at >= %s
            ORDER BY token_id, received_at
        """
    else:
        sql = """
            WITH latest_market AS (
                SELECT DISTINCT ON (m.market_id)
                    m.market_id, m.closed, m.accepting_orders, m.end_date
                FROM market_snapshots m
                JOIN (
                    SELECT DISTINCT market_id
                    FROM wss_book_updates
                    WHERE received_at >= %s
                ) w USING (market_id)
                ORDER BY m.market_id, m.created_at DESC
            )
            SELECT w.token_id, w.observed_at, w.received_at
            FROM wss_book_updates w
            JOIN latest_market m USING (market_id)
            WHERE w.received_at >= %s
              AND NOT m.closed
              AND m.accepting_orders
              AND (m.end_date IS NULL OR m.end_date > now())
            ORDER BY w.token_id, w.received_at
        """
    params: tuple[object, ...] = (since,) if include_inactive else (since, since)
    rows = store.conn.execute(sql, params).fetchall()

    by_token: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for token_id, observed_at, received_at in rows:
        by_token[str(token_id)].append((observed_at, received_at))

    active = {
        token_id: timestamps
        for token_id, timestamps in by_token.items()
        if len(timestamps) >= min_updates
    }
    event_gaps: list[float] = []
    reception_gaps: list[float] = []
    token_p95: dict[str, float] = {}
    for token_id, timestamps in active.items():
        obs = gaps([item[0] for item in timestamps], warmup_minutes=warmup_minutes)
        rec = gaps([item[1] for item in timestamps], warmup_minutes=warmup_minutes)
        event_gaps.extend(obs)
        reception_gaps.extend(rec)
        token_p95[token_id] = float(summary(rec)["p95_s"])

    worst = sorted(token_p95.items(), key=lambda item: item[1], reverse=True)[:5]
    return {
        "since": since.isoformat(),
        "hours": hours,
        "min_updates": min_updates,
        "market_filter": "all" if include_inactive else "active",
        "rows": len(rows),
        "tokens": len(by_token),
        "active_tokens": len(active),
        "event": summary(event_gaps),
        "reception": summary(reception_gaps),
        "worst_token_p95": [{"token_id": token_id, "p95_s": p95} for token_id, p95 in worst],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--hours", type=float, default=24.0)
    parser.add_argument("--warmup-minutes", type=float, default=0.0)
    parser.add_argument(
        "--min-updates",
        type=int,
        default=1,
        help="only include tokens with at least this many updates (default: 1)",
    )
    parser.add_argument(
        "--include-inactive",
        action="store_true",
        help="include closed, non-accepting, and past-end-date markets",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()

    with PostgresStore(args.dsn) as store:
        report = build_report(
            store,
            hours=args.hours,
            warmup_minutes=args.warmup_minutes,
            min_updates=args.min_updates,
            include_inactive=args.include_inactive,
        )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    event = report["event"]
    reception = report["reception"]
    print(
        f"wss_book rows={report['rows']} tokens={report['tokens']} "
        f"active_tokens={report['active_tokens']} min_updates={report['min_updates']} "
        f"market_filter={report['market_filter']} window={args.hours:g}h"
    )
    print(
        "event gaps "
        f"p50={event['p50_s']:.3f}s p95={event['p95_s']:.3f}s "
        f"p99={event['p99_s']:.3f}s max={event['max_s']:.3f}s "
        f">5s={event['gt_5s']} >120s={event['gt_120s']}"
    )
    print(
        "reception gaps "
        f"p50={reception['p50_s']:.3f}s p95={reception['p95_s']:.3f}s "
        f"p99={reception['p99_s']:.3f}s max={reception['max_s']:.3f}s "
        f">5s={reception['gt_5s']} >120s={reception['gt_120s']}"
    )
    for item in report["worst_token_p95"]:
        print(f"worst token p95={item['p95_s']:.3f}s {item['token_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
