"""Read-only maker/taker execution-style primitives.

The model is deliberately narrow and conservative in what it does not assume:

* taker fills walk the stored ask ladder, so a 100-share sweep pays its real
  average price instead of the top-of-book ask;
* maker fills use the first future SELL trade at or through the posted bid, or
  the first future quote whose ask crosses the bid. Queue position is not
  modeled, so this is an upper bound on fill probability;
* the maker entry fee is zero; the 25% maker rebate is not credited;
* both styles are marked at the same absolute exit time, using the latest
  executable bid within the quote-gap limit.

The report consumes stored books, quotes and trades; it never places orders.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import mean, median

from polyweather.models.economics import PaperFill, paper_fill_asks

FEE_RATE = 0.05
MAKER_REBATE_RATE = 0.25
MIN_ORDER_SIZE = 5.0


@dataclass(frozen=True, slots=True)
class Book:
    token_id: str
    ts: datetime
    bid: float
    ask: float
    bid_size: float
    ask_size: float
    asks: tuple[tuple[float, float], ...]


@dataclass(frozen=True, slots=True)
class Quote:
    ts: datetime
    bid: float
    ask: float


@dataclass(frozen=True, slots=True)
class Trade:
    ts: datetime
    price: float
    size: float
    aggressor_side: str | None


@dataclass(frozen=True, slots=True)
class MakerFill:
    ts: datetime
    price: float
    shares: float


@dataclass(frozen=True, slots=True)
class ExecutionRow:
    token_id: str
    book_ts: datetime
    horizon_minutes: int
    spread: float
    taker_entry: float
    taker_fee_per_share: float
    taker_slippage: float
    maker_filled: bool
    maker_entry: float | None
    maker_time_to_fill_s: float | None
    taker_net_bps: float | None
    maker_net_bps: float | None


def taker_entry(book: Book, *, shares: float, fee_rate: float = FEE_RATE) -> PaperFill | None:
    """Walk the stored ask ladder for a full ``shares`` taker buy."""
    if shares < MIN_ORDER_SIZE:
        raise ValueError(f"shares must be at least {MIN_ORDER_SIZE}")
    fill = paper_fill_asks(
        book.asks,
        max_shares=shares,
        max_price=0.999,
        fee_rate=fee_rate,
        min_order_size=shares,
    )
    if fill is None or fill.shares + 1e-9 < shares:
        return None
    return fill


def maker_fill(
    *,
    limit: float,
    shares: float,
    start: datetime,
    until: datetime,
    quotes: Sequence[Quote],
    trades: Sequence[Trade],
) -> MakerFill | None:
    """Return the first touch that would fill a resting buy at ``limit``.

    A quote with ``ask <= limit`` crosses the bid and fills the full order. A
    SELL trade at or through ``limit`` consumes its displayed size; multiple
    trades accumulate until ``shares`` is reached. Quotes and trades must be
    sorted by timestamp. Same-timestamp events are ignored at the entry to
    avoid using the book that produced the decision.
    """
    if shares < MIN_ORDER_SIZE:
        raise ValueError(f"shares must be at least {MIN_ORDER_SIZE}")
    if not 0.0 < limit < 1.0:
        raise ValueError("limit must be in (0, 1)")
    events: list[tuple[datetime, int, Quote | Trade]] = [
        (quote.ts, 0, quote)
        for quote in quotes
        if start < quote.ts <= until
    ]
    events.extend(
        (trade.ts, 1, trade)
        for trade in trades
        if start < trade.ts <= until
    )
    events.sort(key=lambda item: (item[0], item[1]))
    filled = 0.0
    for ts, _kind, event in events:
        if isinstance(event, Quote):
            if event.ask <= limit:
                return MakerFill(ts=ts, price=limit, shares=shares)
            continue
        trade = event
        if trade.aggressor_side != "SELL" or trade.price > limit:
            continue
        filled += trade.size
        if filled + 1e-9 >= shares:
            return MakerFill(ts=ts, price=limit, shares=shares)
    return None


def markout_bps(
    *,
    entry_price: float,
    entry_fee_per_share: float,
    exit_quote: Quote,
    fee_rate: float = FEE_RATE,
) -> tuple[float, float]:
    """Return ``(net_bps, gross_mid_bps)`` for a long position exit at the bid.

    The exit is a taker sell, so its fee is charged per share even when the
    entry was a maker fill. The maker rebate is not credited.
    """
    gross_mid = (exit_quote.bid + exit_quote.ask) / 2.0 - entry_price
    exit_fee = fee_rate * exit_quote.bid * (1.0 - exit_quote.bid)
    net = exit_quote.bid - entry_price - entry_fee_per_share - exit_fee
    if entry_price <= 0.0:
        raise ValueError("entry_price must be positive")
    return net / entry_price * 10000.0, gross_mid / entry_price * 10000.0


def _mean(values: list[float]) -> float | None:
    return mean(values) if values else None


def _median(values: list[float]) -> float | None:
    return median(values) if values else None


def _win_rate(values: list[float]) -> float | None:
    return sum(1 for value in values if value > 0.0) / len(values) if values else None


def _style_summary(
    rows: list[ExecutionRow],
    *,
    maker: bool,
    denominator: int | None = None,
    fee_rate: float = FEE_RATE,
) -> dict[str, object]:
    if maker:
        filled = [row for row in rows if row.maker_filled]
        entries = [row.maker_entry for row in filled if row.maker_entry is not None]
        times = [
            row.maker_time_to_fill_s
            for row in filled
            if row.maker_time_to_fill_s is not None
        ]
        nets = [
            row.maker_net_bps
            for row in filled
            if row.maker_net_bps is not None
        ]
        fees: list[float] = [0.0]
        slippages: list[float] = []
    else:
        filled = rows
        entries = [row.taker_entry for row in rows]
        times = []
        nets = [row.taker_net_bps for row in rows if row.taker_net_bps is not None]
        fees = [row.taker_fee_per_share for row in rows]
        slippages = [row.taker_slippage for row in rows]
    total = denominator if denominator is not None else len(rows)
    return {
        "books": len(rows),
        "denominator": total,
        "fills": len(filled),
        "fill_rate": len(filled) / total if total else None,
        "mean_entry": _mean(entries),
        "mean_entry_slippage": _mean(slippages),
        "median_entry_slippage": _median(slippages),
        "swept_entries": sum(1 for value in slippages if value > 0.001),
        "mean_fee_per_share": _mean(fees),
        "fee_rate": 0.0 if maker else fee_rate,
        "rebate_rate": MAKER_REBATE_RATE if maker else 0.0,
        "rebate_modeled": False,
        "markout_n": len(nets),
        "mean_net_bps": _mean(nets),
        "median_net_bps": _median(nets),
        "win_rate": _win_rate(nets),
        "mean_time_to_fill_s": _mean(times),
        "median_time_to_fill_s": _median(times),
    }


def _spread_bucket(spread: float) -> str:
    if spread <= 0.01:
        return "<=0.01"
    if spread <= 0.03:
        return "0.01-0.03"
    return ">0.03"


def _summarize_horizon(
    rows: list[ExecutionRow],
    *,
    selected_books: int,
    fee_rate: float,
) -> dict[str, object]:
    paired = [
        row
        for row in rows
        if row.taker_net_bps is not None and row.maker_net_bps is not None
    ]
    deltas = [
        row.maker_net_bps - row.taker_net_bps
        for row in paired
        if row.maker_net_bps is not None and row.taker_net_bps is not None
    ]
    by_spread: dict[str, list[ExecutionRow]] = defaultdict(list)
    for row in rows:
        by_spread[_spread_bucket(row.spread)].append(row)
    return {
        "books": len(rows),
        "selected_books": selected_books,
        "taker": _style_summary(
            rows,
            maker=False,
            denominator=selected_books,
            fee_rate=fee_rate,
        ),
        "maker": _style_summary(
            rows,
            maker=True,
            denominator=selected_books,
            fee_rate=fee_rate,
        ),
        "paired": {
            "n": len(paired),
            "mean_taker_net_bps": _mean(
                [row.taker_net_bps for row in paired if row.taker_net_bps is not None]
            ),
            "mean_maker_net_bps": _mean(
                [row.maker_net_bps for row in paired if row.maker_net_bps is not None]
            ),
            "mean_maker_minus_taker_bps": _mean(deltas),
            "positive_delta_rate": _win_rate(deltas),
        },
        "by_spread": {
            bucket: {
                "books": len(group),
                "maker_fill_rate": (
                    sum(1 for row in group if row.maker_filled) / len(group)
                    if group
                    else None
                ),
                "taker": _style_summary(group, maker=False, fee_rate=fee_rate),
                "maker": _style_summary(group, maker=True, fee_rate=fee_rate),
            }
            for bucket, group in sorted(by_spread.items())
        },
    }


def summarize_execution(
    rows: Iterable[ExecutionRow],
    *,
    selected_books: int | None = None,
    fee_rate: float = FEE_RATE,
) -> dict[str, object]:
    """Aggregate paired maker/taker rows by horizon, style, spread and pair.

    ``selected_books`` is the number of books that passed the book filters
    before quote/taker availability was checked. It is the denominator for
    fill rates; rows are counted per horizon, so ``len(rows)`` is not a book
    denominator.
    """
    row_list = list(rows)
    observable_books = len({(row.token_id, row.book_ts) for row in row_list})
    total_books = selected_books if selected_books is not None else observable_books
    if total_books < observable_books:
        raise ValueError("selected_books cannot be smaller than observable books")
    by_horizon: dict[int, list[ExecutionRow]] = defaultdict(list)
    for row in row_list:
        by_horizon[row.horizon_minutes].append(row)
    horizons = sorted(by_horizon)
    return {
        "observable_rows": len(row_list),
        "observable_books": observable_books,
        "selected_books": total_books,
        "tokens": len({row.token_id for row in row_list}),
        "horizons_minutes": horizons,
        "by_horizon": {
            str(horizon): _summarize_horizon(
                by_horizon[horizon],
                selected_books=total_books,
                fee_rate=fee_rate,
            )
            for horizon in horizons
        },
    }


def window_bounds(
    rows: Sequence[Quote | Trade],
    *,
    start: datetime,
    until: datetime,
) -> tuple[int, int]:
    """Return the half-open index window for sorted ``rows`` in ``(start, until]``."""
    times = [row.ts for row in rows]
    return bisect_right(times, start), bisect_right(times, until)


def quote_at_or_before(
    quotes: Sequence[Quote],
    *,
    target: datetime,
    earliest: datetime,
    max_gap_seconds: float,
    times: Sequence[datetime] | None = None,
) -> Quote | None:
    """Return the latest quote at/before ``target`` within the allowed gap."""
    if not quotes:
        return None
    quote_times = times if times is not None else [quote.ts for quote in quotes]
    index = bisect_right(quote_times, target) - 1
    if index < 0:
        return None
    quote = quotes[index]
    if quote.ts < earliest:
        return None
    if (target - quote.ts).total_seconds() > max_gap_seconds:
        return None
    return quote


__all__ = [
    "Book",
    "ExecutionRow",
    "FEE_RATE",
    "MakerFill",
    "MAKER_REBATE_RATE",
    "MIN_ORDER_SIZE",
    "Quote",
    "Trade",
    "maker_fill",
    "markout_bps",
    "quote_at_or_before",
    "summarize_execution",
    "taker_entry",
    "window_bounds",
]
