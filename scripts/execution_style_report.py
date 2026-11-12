#!/usr/bin/env python
"""Compare maker and taker entries on the same stored books and exit time.

For every selected two-sided book the script computes:

* a taker buy walking the stored ask ladder for the requested size;
* a resting buy at the best bid, filled by the first crossing quote or by
  aggregated SELL trades, with zero maker fee and no rebate credit;
* net markouts for both styles at ``book_time + horizon`` using the latest
  executable bid within the quote-gap limit.

Maker fills are optimistic: queue position and partial fills are not modeled.
The report is read-only and never places orders.

Example:
    .venv/bin/python scripts/execution_style_report.py \
        --start 2026-11-10 --end 2026-11-12 --shares 5 --horizons 1,5,60
    .venv/bin/python scripts/execution_style_report.py --json
"""

from __future__ import annotations

import argparse
import json
import os
from bisect import bisect_right
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby
from typing import Any

from polyweather.ops.execution_style import (
    FEE_RATE,
    Book,
    ExecutionRow,
    Quote,
    Trade,
    maker_fill,
    markout_bps,
    quote_at_or_before,
    summarize_execution,
    taker_entry,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _horizons(value: str) -> tuple[int, ...]:
    try:
        parsed = tuple(
            sorted({int(item.strip()) for item in value.split(",") if item.strip()})
        )
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "horizons must be comma-separated integers",
        ) from exc
    if not parsed or any(horizon <= 0 for horizon in parsed):
        raise argparse.ArgumentTypeError("horizons must be positive")
    return parsed


def _parse_asks(raw: Any) -> tuple[tuple[float, float], ...]:
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list):
        return ()
    levels: list[tuple[float, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            price = float(item["price"])
            size = float(item["size"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0.0 < price < 1.0 and size > 0.0:
            levels.append((price, size))
    return tuple(levels)


def _books(
    store: PostgresStore,
    *,
    start: date,
    end: date,
    shares: float,
    horizon_minutes: int,
    max_quote_gap_seconds: int,
    min_book_interval_seconds: int,
) -> list[Book]:
    rows = store.conn.execute(
        """
        WITH latest_market AS (
            SELECT DISTINCT ON (market_id) market_id, end_date
            FROM market_snapshots
            ORDER BY market_id, snapshot_id DESC
        )
        SELECT b.token_id, b.observed_at, b.best_bid, b.best_ask,
               b.bid_size, b.ask_size, b.asks
        FROM book_snapshots b
        JOIN latest_market m USING (market_id)
        WHERE b.observed_at >= %s
          AND b.observed_at < %s
          AND b.best_bid IS NOT NULL
          AND b.best_ask IS NOT NULL
          AND b.best_bid > 0
          AND b.best_ask < 1
          AND b.best_bid < b.best_ask
          AND b.bid_size >= %s
          AND b.ask_size > 0
          AND (m.end_date IS NULL OR m.end_date >= b.observed_at + %s)
        ORDER BY b.token_id, b.observed_at
        """,
        (
            datetime.combine(start, time.min, tzinfo=UTC),
            datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC),
            shares,
            timedelta(
                minutes=horizon_minutes,
                seconds=max_quote_gap_seconds,
            ),
        ),
    ).fetchall()
    books: list[Book] = []
    last_seen: dict[str, datetime] = {}
    for token_id, observed_at, bid, ask, bid_size, ask_size, raw_asks in rows:
        previous = last_seen.get(str(token_id))
        if previous is not None and (
            observed_at - previous
        ).total_seconds() < min_book_interval_seconds:
            continue
        asks = _parse_asks(raw_asks)
        if not asks:
            continue
        last_seen[str(token_id)] = observed_at
        books.append(
            Book(
                token_id=str(token_id),
                ts=observed_at,
                bid=float(bid),
                ask=float(ask),
                bid_size=float(bid_size),
                ask_size=float(ask_size),
                asks=asks,
            ),
        )
    return books


def _ticks(
    store: PostgresStore,
    *,
    token_id: str,
    start: datetime,
    end: datetime,
) -> tuple[list[Quote], list[Trade]]:
    quote_rows = store.conn.execute(
        """
        SELECT observed_at, bid_price, ask_price
        FROM quote_ticks
        WHERE token_id = %s
          AND observed_at >= %s
          AND observed_at <= %s
          AND bid_price IS NOT NULL
          AND ask_price IS NOT NULL
          AND bid_price > 0
          AND ask_price > 0
          AND bid_size > 0
          AND ask_size > 0
          AND bid_price < ask_price
        ORDER BY observed_at
        """,
        (token_id, start, end),
    ).fetchall()
    quotes = [
        Quote(ts=row[0], bid=float(row[1]), ask=float(row[2]))
        for row in quote_rows
    ]
    trade_rows = store.conn.execute(
        """
        SELECT observed_at, price, size, aggressor_side
        FROM trade_ticks
        WHERE token_id = %s
          AND observed_at >= %s
          AND observed_at <= %s
          AND price > 0
          AND price < 1
          AND size > 0
        ORDER BY observed_at
        """,
        (token_id, start, end),
    ).fetchall()
    trades = [
        Trade(
            ts=row[0],
            price=float(row[1]),
            size=float(row[2]),
            aggressor_side=row[3],
        )
        for row in trade_rows
    ]
    return quotes, trades


def _rows(
    store: PostgresStore,
    *,
    start: date,
    end: date,
    shares: float,
    horizons: tuple[int, ...],
    min_book_interval_seconds: int,
    max_quote_gap_seconds: int,
    fee_rate: float,
) -> tuple[list[ExecutionRow], dict[str, int], int]:
    max_horizon_minutes = max(horizons)
    books = _books(
        store,
        start=start,
        end=end,
        shares=shares,
        horizon_minutes=max_horizon_minutes,
        max_quote_gap_seconds=max_quote_gap_seconds,
        min_book_interval_seconds=min_book_interval_seconds,
    )
    rows: list[ExecutionRow] = []
    skipped = {"no_taker_fill": 0, "no_book_ticks": 0}
    max_horizon = timedelta(minutes=max_horizon_minutes)
    for token_id, token_books_iter in groupby(books, key=lambda book: book.token_id):
        token_books = list(token_books_iter)
        token_start = token_books[0].ts
        token_end = token_books[-1].ts + max_horizon
        quotes, trades = _ticks(
            store,
            token_id=token_id,
            start=token_start,
            end=token_end + timedelta(seconds=max_quote_gap_seconds),
        )
        if not quotes:
            skipped["no_book_ticks"] += len(token_books)
            continue
        quote_times = [quote.ts for quote in quotes]
        trade_times = [trade.ts for trade in trades]
        for book in token_books:
            taker = taker_entry(book, shares=shares, fee_rate=fee_rate)
            if taker is None:
                skipped["no_taker_fill"] += 1
                continue
            for horizon_minutes in horizons:
                exit_target = book.ts + timedelta(minutes=horizon_minutes)
                taker_exit = quote_at_or_before(
                    quotes,
                    target=exit_target,
                    earliest=book.ts,
                    max_gap_seconds=max_quote_gap_seconds,
                    times=quote_times,
                )
                maker = maker_fill(
                    limit=book.bid,
                    shares=shares,
                    start=book.ts,
                    until=exit_target,
                    quotes=quotes[
                        bisect_right(quote_times, book.ts) : bisect_right(
                            quote_times,
                            exit_target,
                        )
                    ],
                    trades=trades[
                        bisect_right(trade_times, book.ts) : bisect_right(
                            trade_times,
                            exit_target,
                        )
                    ],
                )
                maker_exit = None
                if maker is not None and maker.ts <= exit_target:
                    maker_exit = quote_at_or_before(
                        quotes,
                        target=exit_target,
                        earliest=maker.ts,
                        max_gap_seconds=max_quote_gap_seconds,
                        times=quote_times,
                    )
                taker_net = (
                    markout_bps(
                        entry_price=taker.average_price,
                        entry_fee_per_share=taker.fee_per_share,
                        exit_quote=taker_exit,
                        fee_rate=fee_rate,
                    )[0]
                    if taker_exit is not None
                    else None
                )
                maker_net = (
                    markout_bps(
                        entry_price=maker.price,
                        entry_fee_per_share=0.0,
                        exit_quote=maker_exit,
                        fee_rate=fee_rate,
                    )[0]
                    if maker is not None and maker_exit is not None
                    else None
                )
                rows.append(
                    ExecutionRow(
                        token_id=token_id,
                        book_ts=book.ts,
                        horizon_minutes=horizon_minutes,
                        spread=book.ask - book.bid,
                        taker_entry=taker.average_price,
                        taker_fee_per_share=taker.fee_per_share,
                        taker_slippage=max(0.0, taker.average_price - book.ask),
                        maker_filled=maker is not None,
                        maker_entry=maker.price if maker is not None else None,
                        maker_time_to_fill_s=(
                            (maker.ts - book.ts).total_seconds()
                            if maker is not None
                            else None
                        ),
                        taker_net_bps=taker_net,
                        maker_net_bps=maker_net,
                    ),
                )
    return rows, skipped, len(books)

def _fmt(value: object, digits: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _text(report: dict[str, object]) -> None:
    horizons = ",".join(str(item) for item in report["horizons_minutes"])  # type: ignore[union-attr]
    print(
        f"execution observable_rows={report['observable_rows']} "
        f"observable_books={report['observable_books']} "
        f"selected={report['selected_books']} tokens={report['tokens']} "
        f"shares={report['shares']} horizons={horizons}m "
        f"fee_rate={report['fee_rate']}",
    )
    for horizon, values in report["by_horizon"].items():  # type: ignore[union-attr]
        print(
            f"horizon {horizon}m books={values['books']} "
            f"selected={values['selected_books']}",
        )
        print(
            "style fills fill_rate mean_entry entry_slip swept entry_fee "
            "markout_n mean_net_bps median_net_bps win_rate fill_time_s",
        )
        for style in ("taker", "maker"):
            style_values = values[style]
            print(
                f"{style:<6} {style_values['fills']} "
                f"{_fmt(style_values['fill_rate'], 3)} "
                f"{_fmt(style_values['mean_entry'], 4)} "
                f"{_fmt(style_values['mean_entry_slippage'], 5)} "
                f"{style_values['swept_entries']} "
                f"{_fmt(style_values['mean_fee_per_share'], 5)} "
                f"{style_values['markout_n']} "
                f"{_fmt(style_values['mean_net_bps'])} "
                f"{_fmt(style_values['median_net_bps'])} "
                f"{_fmt(style_values['win_rate'], 3)} "
                f"{_fmt(style_values['median_time_to_fill_s'])}",
            )
        paired = values["paired"]
        print(
            f"paired n={paired['n']} "
            f"taker_bps={_fmt(paired['mean_taker_net_bps'])} "
            f"maker_bps={_fmt(paired['mean_maker_net_bps'])} "
            f"delta_bps={_fmt(paired['mean_maker_minus_taker_bps'])} "
            f"positive_delta_rate={_fmt(paired['positive_delta_rate'], 3)}",
        )
        for bucket, spread_values in values["by_spread"].items():
            print(
                f"  spread {bucket}: books={spread_values['books']} "
                f"maker_fill={_fmt(spread_values['maker_fill_rate'], 3)} "
                f"taker_bps={_fmt(spread_values['taker']['mean_net_bps'])} "
                f"maker_bps={_fmt(spread_values['maker']['mean_net_bps'])}",
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_date, default=date.today() - timedelta(days=2))
    parser.add_argument("--end", type=_date, default=date.today())
    parser.add_argument(
        "--shares",
        type=float,
        default=5.0,
        help="order size per book; must be at least the venue minimum of 5",
    )
    parser.add_argument(
        "--horizons",
        type=_horizons,
        default=(1, 5, 60),
        help="comma-separated markout horizons in minutes (default: 1,5,60)",
    )
    parser.add_argument(
        "--min-book-interval-seconds",
        type=int,
        default=300,
        help="keep at most one book per token in this interval (default: 300)",
    )
    parser.add_argument("--max-quote-gap-seconds", type=int, default=300)
    parser.add_argument("--fee-rate", type=float, default=FEE_RATE)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.shares < 5:
        parser.error("--shares must be at least 5")
    if not args.horizons:
        parser.error("--horizons must not be empty")
    if args.min_book_interval_seconds < 0:
        parser.error("--min-book-interval-seconds must be non-negative")
    if args.max_quote_gap_seconds <= 0:
        parser.error("--max-quote-gap-seconds must be positive")
    if not 0.0 <= args.fee_rate < 1.0:
        parser.error("--fee-rate must be in [0, 1)")

    with PostgresStore(args.dsn) as store:
        rows, skipped, selected = _rows(
            store,
            start=args.start,
            end=args.end,
            shares=args.shares,
            horizons=args.horizons,
            min_book_interval_seconds=args.min_book_interval_seconds,
            max_quote_gap_seconds=args.max_quote_gap_seconds,
            fee_rate=args.fee_rate,
        )
    report = summarize_execution(
        rows,
        selected_books=selected,
        fee_rate=args.fee_rate,
    )
    report.update(
        {
            "start": args.start.isoformat(),
            "end": args.end.isoformat(),
            "shares": args.shares,
            "horizons_minutes": list(args.horizons),
            "min_book_interval_seconds": args.min_book_interval_seconds,
            "max_quote_gap_seconds": args.max_quote_gap_seconds,
            "fee_rate": args.fee_rate,
            "selected_books": selected,
            "skipped": skipped,
            "maker_model": "first quote cross or accumulated SELL trades; no queue",
            "rebate_policy": "25% maker rebate not credited",
            "rows": [
                {
                    "token_id": row.token_id,
                    "book_ts": row.book_ts.isoformat(),
                    "horizon_minutes": row.horizon_minutes,
                    "spread": row.spread,
                    "taker_entry": row.taker_entry,
                    "taker_fee_per_share": row.taker_fee_per_share,
                    "taker_slippage": row.taker_slippage,
                    "maker_filled": row.maker_filled,
                    "maker_entry": row.maker_entry,
                    "maker_time_to_fill_s": row.maker_time_to_fill_s,
                    "taker_net_bps": row.taker_net_bps,
                    "maker_net_bps": row.maker_net_bps,
                }
                for row in rows
            ],
        },
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        _text(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
