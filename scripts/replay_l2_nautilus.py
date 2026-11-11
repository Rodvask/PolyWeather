"""Replay persisted L2 book snapshots through the Nautilus entry harness.

Example:
    .venv/bin/python scripts/replay_l2_nautilus.py \
      --token-id 5465... --market-id 6898135 \
      --start 2026-11-10T14:45:00Z --end 2026-11-10T15:00:00Z \
      --quantity 100 --limit 0.999 --compare-shadow

The window is half-open and point-in-time. Each stored snapshot is a complete
book reset; the order is one IOC at the first snapshot at/after ``--entry-at``
(or the first snapshot in the window). ``--compare-shadow`` prints the latest
paper fill for the same token and, unless ``--entry-at`` is given, aligns the
replay entry to that decision's ``book_observed_at`` so both sides use the same
book. This makes capacity and fee assumptions directly comparable to
Nautilus's matching engine.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from decimal import Decimal

from polyweather.data.clob import OrderBook
from polyweather.execution.nautilus_backtest import (
    BookSnapshot,
    Level,
    run_l2_entry_backtest,
)
from polyweather.execution.replay import datetime_to_ns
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


def _snapshot(observed_at: datetime, book: OrderBook) -> BookSnapshot:
    return BookSnapshot(
        ts_ns=datetime_to_ns(observed_at),
        bids=tuple(Level(level.price, level.size) for level in book.bids),
        asks=tuple(Level(level.price, level.size) for level in book.asks),
    )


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
    parser.add_argument("--compare-shadow", action="store_true")
    args = parser.parse_args()
    if args.end <= args.start:
        parser.error("--end must be after --start")

    with PostgresStore(args.dsn) as store:
        rows = store.book_window(args.token_id, start=args.start, end=args.end)
        paper = None
        if args.compare_shadow:
            paper = store.conn.execute(
                """
                SELECT fill_shares, fill_average_price, fill_notional, fill_fee,
                       probability_lcb, decision, created_at, book_observed_at
                FROM shadow_decisions
                WHERE yes_token = %s
                ORDER BY decision_id DESC
                LIMIT 1
                """,
                (args.token_id,),
            ).fetchone()

    books: list[BookSnapshot] = []
    skipped = 0
    for observed_at, book in rows:
        try:
            books.append(_snapshot(observed_at, book))
        except ValueError:
            skipped += 1
    if not books:
        print(
            f"no replayable L2 snapshots in window; rows={len(rows)} skipped={skipped}",
        )
        return 1

    first = books[0]
    print(
        f"snapshots={len(books)} skipped={skipped} "
        f"first={first.ts_ns} last={books[-1].ts_ns} "
        f"first_bid={max((level.price for level in first.bids), default=None)} "
        f"first_ask={min((level.price for level in first.asks), default=None)}",
    )
    settlement_price = None
    if args.settlement != "none":
        settlement_price = Decimal("1") if args.settlement == "yes" else Decimal("0")
    paper_book_observed_at = paper[7] if paper is not None else None
    if args.entry_at is not None:
        entry_ts_ns = datetime_to_ns(args.entry_at)
    elif args.compare_shadow and paper_book_observed_at is not None:
        entry_ts_ns = datetime_to_ns(paper_book_observed_at)
        print(
            f"entry aligned to shadow book_observed_at={paper_book_observed_at.isoformat()}",
        )
    else:
        entry_ts_ns = None
    result = run_l2_entry_backtest(
        token_id=args.token_id,
        market_id=args.market_id,
        books=books,
        quantity=args.quantity,
        limit_price=args.limit,
        entry_ts_ns=entry_ts_ns,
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

    if paper is not None:
        shares, average, notional, fee, p_lcb, decision, created_at, _ = paper
        print(
            "paper "
            f"decision={decision} shares={shares} average={average} "
            f"notional={notional} fee={fee} p_lcb={p_lcb} at={created_at.isoformat()}",
        )
        if shares is not None and result.filled_quantity != Decimal(str(shares)):
            print("paper Nautilus filled_quantity differs")
        if average is not None and result.average_price != Decimal(str(average)):
            print("paper Nautilus average_price differs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
