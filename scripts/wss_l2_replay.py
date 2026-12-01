#!/usr/bin/env python
"""Replay one token's stored WSS L2 book from its latest native snapshot.

The replay is read-only and fails closed if there is no WSS snapshot at or
before ``--as-of``. Stored rows are periodic full-book snapshots, so each row
is its own anchor and the replay result is the last snapshot at or before
``--as-of``. REST ``book_snapshots`` are deliberately not used as an anchor:
they come from a separate polling path, even though their price levels could
be applied.

Example:
    .venv/bin/python scripts/wss_l2_replay.py --latest
    .venv/bin/python scripts/wss_l2_replay.py --token-id TOKEN --as-of 2026-11-16T00:00:00Z --json
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from polyweather.domain.models import WssBookLevel
from polyweather.ops.wss_book import MissingSnapshotError, replay
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _levels(raw: object) -> tuple[WssBookLevel, ...]:
    if not isinstance(raw, list):
        return ()
    levels: list[WssBookLevel] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        levels.append(
            WssBookLevel(
                action=str(item.get("action", "")),
                side=None if item.get("side") is None else str(item["side"]),
                price=str(item.get("price", "")),
                size=str(item.get("size", "")),
                order_id=(
                    None if item.get("order_id") is None else int(item["order_id"])
                ),
            )
        )
    return tuple(levels)


def _latest_token(store: PostgresStore) -> str | None:
    row = store.conn.execute(
        """
        SELECT token_id
        FROM wss_book_updates
        WHERE is_snapshot IS TRUE
        ORDER BY received_at DESC
        LIMIT 1
        """
    ).fetchone()
    return None if row is None else str(row[0])


def _load_rows(
    store: PostgresStore,
    *,
    token_id: str,
    as_of: datetime,
) -> tuple[datetime | None, list[tuple[bool | None, tuple[WssBookLevel, ...]]]]:
    anchor = store.conn.execute(
        """
        SELECT max(received_at)
        FROM wss_book_updates
        WHERE token_id = %s AND is_snapshot IS TRUE AND received_at <= %s
        """,
        (token_id, as_of),
    ).fetchone()[0]
    if anchor is None:
        return None, []
    rows = store.conn.execute(
        """
        SELECT is_snapshot, levels
        FROM wss_book_updates
        WHERE token_id = %s AND received_at >= %s AND received_at <= %s
          AND levels IS NOT NULL
        ORDER BY received_at, book_update_id
        """,
        (token_id, anchor, as_of),
    ).fetchall()
    return anchor, [
        (None if is_snapshot is None else bool(is_snapshot), _levels(levels))
        for is_snapshot, levels in rows
    ]


def build_replay(
    store: PostgresStore,
    *,
    token_id: str,
    as_of: datetime,
    max_price: Decimal = Decimal("0.99"),
) -> dict[str, Any]:
    anchor, rows = _load_rows(store, token_id=token_id, as_of=as_of)
    result: dict[str, Any] = {
        "token_id": token_id,
        "as_of": as_of.isoformat(),
        "snapshot_at": None if anchor is None else anchor.isoformat(),
        "rows": len(rows),
        "status": "ok",
    }
    if anchor is None:
        result["status"] = "missing_snapshot"
        return result
    try:
        book = replay(rows)
    except MissingSnapshotError as exc:
        result["status"] = "invalid_replay"
        result["error"] = str(exc)
        return result
    depth, depth_levels = book.depth_at(max_price)
    result.update(
        {
            "best_bid": None if book.best_bid is None else str(book.best_bid),
            "best_ask": None if book.best_ask is None else str(book.best_ask),
            "mid": None if book.mid is None else str(book.mid),
            "spread": None if book.spread is None else str(book.spread),
            "bid_levels": len(book.bids),
            "ask_levels": len(book.asks),
            "bid_depth": str(sum(book.bids.values(), Decimal(0))),
            "ask_depth": str(sum(book.asks.values(), Decimal(0))),
            "depth_at_limit": str(depth),
            "depth_levels": depth_levels,
            "max_price": str(max_price),
        }
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--token-id")
    parser.add_argument("--latest", action="store_true", help="use the latest snapshot token")
    parser.add_argument(
        "--as-of",
        help="ISO timestamp; default: now",
    )
    parser.add_argument("--max-price", type=Decimal, default=Decimal("0.99"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.latest and args.token_id:
        parser.error("--latest and --token-id are mutually exclusive")
    if not args.latest and not args.token_id:
        parser.error("pass --token-id or --latest")
    as_of = (
        datetime.now(UTC)
        if args.as_of is None
        else datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
    )
    with PostgresStore(args.dsn) as store:
        token_id = _latest_token(store) if args.latest else args.token_id
        if token_id is None:
            print("no WSS snapshot persisted")
            return 2
        result = build_replay(
            store,
            token_id=token_id,
            as_of=as_of,
            max_price=args.max_price,
        )
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            f"token={result['token_id']} status={result['status']} "
            f"snapshot={result['snapshot_at']} rows={result['rows']}"
        )
        if result["status"] == "ok":
            print(
                f"bid={result['best_bid']} ask={result['best_ask']} "
                f"mid={result['mid']} spread={result['spread']} "
                f"bid_depth={result['bid_depth']} ask_depth={result['ask_depth']} "
                f"depth_at_{result['max_price']}={result['depth_at_limit']}"
            )
    return 0 if result["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
