"""Replay real persisted CLOB quotes through the Nautilus entry harness.

Example:
    .venv/bin/python scripts/replay_quotes_nautilus.py \
      --token-id 8695649666... --market-id 6845859 \
      --start 2026-11-10T17:00:00Z --end 2026-11-10T18:00:00Z \
      --quantity 10 --limit 0.68 --settlement none

The quote window is half-open and point-in-time. The order is a single IOC at
the first quote at/after ``--entry-at`` (or the first quote in the window).
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from decimal import Decimal

from polyweather.execution.nautilus_backtest import run_entry_backtest
from polyweather.execution.replay import datetime_to_ns, quotes_from_ticks
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _parse_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid datetime: {value}") from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("datetime must include a timezone")
    return parsed.astimezone(UTC)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--token-id", required=True)
    parser.add_argument("--market-id", required=True)
    parser.add_argument("--start", type=_parse_datetime, required=True)
    parser.add_argument("--end", type=_parse_datetime, required=True)
    parser.add_argument("--entry-at", type=_parse_datetime)
    parser.add_argument("--quantity", type=Decimal, required=True)
    parser.add_argument("--limit", type=Decimal, required=True)
    parser.add_argument("--fee-rate", type=Decimal, default=Decimal("0.05"))
    parser.add_argument("--settlement", choices=("yes", "no", "none"), default="none")
    args = parser.parse_args()
    if args.end <= args.start:
        parser.error("--end must be after --start")

    with PostgresStore(args.dsn) as store:
        rows = store.quote_window(args.token_id, start=args.start, end=args.end)

    quotes = quotes_from_ticks(rows)
    if not quotes:
        print("no executable quotes in the requested window")
        return 1

    print(
        f"quotes={len(quotes)} first={quotes[0].ts_ns} last={quotes[-1].ts_ns} "
        f"first_bid={quotes[0].bid} first_ask={quotes[0].ask}",
    )
    settlement_price = None
    if args.settlement != "none":
        settlement_price = Decimal("1") if args.settlement == "yes" else Decimal("0")
    result = run_entry_backtest(
        token_id=args.token_id,
        market_id=args.market_id,
        quotes=quotes,
        quantity=args.quantity,
        limit_price=args.limit,
        entry_ts_ns=None if args.entry_at is None else datetime_to_ns(args.entry_at),
        fee_rate=args.fee_rate,
        settlement_price=settlement_price,
    )

    print(f"fills={len(result.fills)}")
    for fill in result.fills:
        print(
            f"  {fill.side} qty={fill.quantity} price={fill.price} fee={fill.commission}",
        )
    print(f"filled_quantity={result.filled_quantity}")
    print(f"average_price={result.average_price}")
    print(f"commission={result.commission}")
    if result.account_pnl is not None:
        print(f"account_pnl={result.account_pnl}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
