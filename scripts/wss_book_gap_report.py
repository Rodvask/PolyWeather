#!/usr/bin/env python
"""Report per-token WSS L2 book-update gaps.

The heartbeat in ``data_health`` proves that the book stream is alive. This
report reads the append-only ``wss_book_updates`` table and computes both
event-time and reception-time gaps per token. Stored rows are periodic full
snapshots, so a healthy token shows one gap per snapshot interval; G1 uses the
reception-time p95 as its snapshot-cadence check.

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
    min_quote_updates: int = 0,
    live_only: bool = False,
) -> dict[str, Any]:
    if hours <= 0:
        raise ValueError("hours must be positive")
    if min_updates < 1:
        raise ValueError("min_updates must be at least 1")
    if min_quote_updates < 0:
        raise ValueError("min_quote_updates must not be negative")
    since = datetime.now(UTC) - timedelta(hours=hours)
    if live_only:
        sql = """
            WITH latest_market AS (
                SELECT DISTINCT ON (m.market_id)
                    m.market_id, m.closed, m.accepting_orders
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
            ORDER BY w.token_id, w.received_at
        """
        params: tuple[object, ...] = (since, since)
    else:
        sql = """
            SELECT token_id, observed_at, received_at
            FROM wss_book_updates
            WHERE received_at >= %s
            ORDER BY token_id, received_at
        """
        params = (since,)
    rows = store.conn.execute(sql, params).fetchall()

    quote_tokens: set[str] | None = None
    if min_quote_updates > 0:
        quote_rows = store.conn.execute(
            """
            SELECT token_id
            FROM quote_ticks
            WHERE received_at >= %s
            GROUP BY token_id
            HAVING count(*) >= %s
            """,
            (since, min_quote_updates),
        ).fetchall()
        quote_tokens = {str(row[0]) for row in quote_rows}

    by_token: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for token_id, observed_at, received_at in rows:
        by_token[str(token_id)].append((observed_at, received_at))

    active = {
        token_id: timestamps
        for token_id, timestamps in by_token.items()
        if len(timestamps) >= min_updates and (quote_tokens is None or token_id in quote_tokens)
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
        "min_quote_updates": min_quote_updates,
        "market_filter": "live" if live_only else "all",
        "rows": len(rows),
        "tokens": len(by_token),
        "quote_tokens": len(quote_tokens) if quote_tokens is not None else None,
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
        "--min-quote-updates",
        type=int,
        default=0,
        help="only include tokens with at least this many quote updates (default: 0)",
    )
    parser.add_argument(
        "--live-only",
        action="store_true",
        help="only include markets currently open and accepting orders",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()

    with PostgresStore(args.dsn) as store:
        report = build_report(
            store,
            hours=args.hours,
            warmup_minutes=args.warmup_minutes,
            min_updates=args.min_updates,
            min_quote_updates=args.min_quote_updates,
            live_only=args.live_only,
        )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    event = report["event"]
    reception = report["reception"]
    print(
        f"wss_book rows={report['rows']} tokens={report['tokens']} "
        f"active_tokens={report['active_tokens']} min_updates={report['min_updates']} "
        f"min_quote_updates={report['min_quote_updates']} quote_tokens={report['quote_tokens']} "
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
