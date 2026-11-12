#!/usr/bin/env python
"""Backfill Polymarket Data API v2 trades and per-wallet activity.

Trades are fetched by condition id. Activity is user-anchored, so the script
uses wallets observed in those trades and re-queries only this condition for
each wallet. The default wallet cap keeps a broad backfill bounded; raise it
explicitly when needed.

Examples:
    .venv/bin/python scripts/backfill_data_api.py \
        --condition 0x00308dc1b68ab3e0226f9f5f02db0d0e34aed7507dc5f0eaf81a4112d4b7497a
    .venv/bin/python scripts/backfill_data_api.py --condition 0x... --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
from collections import Counter, defaultdict
from typing import Any

from polyweather.data.data_api import DataApiActivity, DataApiClient, DataApiTrade
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
CONDITION_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
BATCH_SIZE = 2_000


def _conditions(raw: list[str]) -> list[str]:
    values = [part.strip() for item in raw for part in item.split(",") if part.strip()]
    if not values:
        raise SystemExit("at least one --condition is required")
    bad = [value for value in values if not CONDITION_RE.fullmatch(value)]
    if bad:
        raise SystemExit(f"invalid condition id(s): {', '.join(bad)}")
    return list(dict.fromkeys(values))


def _timestamp_stats(values: list[int]) -> dict[str, int | None]:
    """Describe the feed's timestamp resolution, not its liveness."""
    if not values:
        return {
            "rows": 0,
            "unique_timestamps": 0,
            "same_second_rows": 0,
            "min_delta_s": None,
            "max_delta_s": None,
            "resolution_s": 1,
        }
    unique = sorted(set(values))
    deltas = [right - left for left, right in zip(unique, unique[1:], strict=False)]
    return {
        "rows": len(values),
        "unique_timestamps": len(unique),
        "same_second_rows": len(values) - len(unique),
        "min_delta_s": min(deltas) if deltas else None,
        "max_delta_s": max(deltas) if deltas else None,
        "resolution_s": 1,
    }


def _trade_stats(trades: list[DataApiTrade]) -> dict[str, Any]:
    stats: dict[str, Any] = _timestamp_stats(
        [int(trade.observed_at.timestamp()) for trade in trades],
    )
    stats["transactions"] = len(
        {trade.transaction_hash for trade in trades if trade.transaction_hash},
    )
    stats["wallets"] = len({trade.proxy_wallet for trade in trades if trade.proxy_wallet})
    return stats


def _activity_stats(activities: list[DataApiActivity]) -> dict[str, Any]:
    stats: dict[str, Any] = _timestamp_stats(
        [int(activity.observed_at.timestamp()) for activity in activities],
    )
    stats["types"] = dict(Counter(activity.activity_type for activity in activities))
    stats["wallets"] = len({activity.proxy_wallet for activity in activities})
    return stats


async def _run(args: argparse.Namespace) -> int:
    conditions = _conditions(args.condition)
    if not 1 <= args.limit <= 1000:
        raise SystemExit("--limit must be in 1..1000")
    if args.activity_wallets < 0:
        raise SystemExit("--activity-wallets must be non-negative")

    store = None if args.dry_run else PostgresStore(args.dsn)
    trade_counts: dict[str, int] = {}
    activity_counts: dict[str, int] = {}
    trade_stats: dict[str, dict[str, Any]] = {}
    activity_stats: dict[str, dict[str, Any]] = {}
    wallets_by_condition: dict[str, set[str]] = defaultdict(set)
    errors = 0
    trade_buffer: list[DataApiTrade] = []
    activity_buffer: list[DataApiActivity] = []

    def flush_trades() -> None:
        if store is not None and trade_buffer:
            store.record_data_api_trades(trade_buffer)
        trade_buffer.clear()

    def flush_activity() -> None:
        if store is not None and activity_buffer:
            store.record_data_api_activity(activity_buffer)
        activity_buffer.clear()

    try:
        async with DataApiClient() as client:
            for condition in conditions:
                trades: list[DataApiTrade] = []
                try:
                    async for trade in client.iter_trades(
                        condition=condition,
                        limit=args.limit,
                        max_pages=args.max_pages,
                        taker_only=args.taker_only,
                    ):
                        trades.append(trade)
                        trade_buffer.append(trade)
                        if len(trade_buffer) >= BATCH_SIZE:
                            flush_trades()
                        if trade.proxy_wallet:
                            wallets_by_condition[condition].add(trade.proxy_wallet)
                except Exception as exc:
                    errors += 1
                    print(f"ERROR trades condition={condition}: {exc}")
                flush_trades()
                trade_counts[condition] = len(trades)
                trade_stats[condition] = _trade_stats(trades)

                activities: list[DataApiActivity] = []
                wallets = sorted(wallets_by_condition[condition])[: args.activity_wallets]
                for wallet in wallets:
                    try:
                        async for activity in client.iter_activity(
                            user=wallet,
                            condition=condition,
                            types=args.activity_types,
                            limit=args.limit,
                            max_pages=args.max_pages,
                        ):
                            activities.append(activity)
                            activity_buffer.append(activity)
                            if len(activity_buffer) >= BATCH_SIZE:
                                flush_activity()
                    except Exception as exc:
                        errors += 1
                        print(f"ERROR activity condition={condition} wallet={wallet}: {exc}")
                flush_activity()
                activity_counts[condition] = len(activities)
                activity_stats[condition] = _activity_stats(activities)
                print(
                    f"condition={condition} trades={len(trades)} "
                    f"activity_rows={len(activities)} activity_wallets={len(wallets)}",
                )
                if store is not None:
                    store.commit()

        # Historical feeds are not live freshness sources. Do not write
        # data_health here: an empty backfill would otherwise leave a permanent
        # unknown-source warning, and lag_s on an archive is not freshness.
        counts = store.counts() if store is not None else {}
    finally:
        if store is not None:
            store.conn.close()

    total_trades = sum(trade_counts.values())
    total_activity = sum(activity_counts.values())
    print(f"SUMMARY conditions={len(conditions)} trades={total_trades} activity={total_activity}")
    print(f"trade_stats={trade_stats}")
    print(f"activity_stats={activity_stats}")
    if counts:
        print(f"db_counts={counts}")
    return 0 if total_trades or total_activity else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--condition", action="append", required=True)
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--activity-wallets", type=int, default=10)
    parser.add_argument("--activity-types", default=None)
    parser.add_argument("--taker-only", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--dry-run", action="store_true")
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
