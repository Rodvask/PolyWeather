"""Convert persisted CLOB quote ticks into Nautilus-compatible quotes."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal

from polyweather.execution.nautilus_backtest import Quote

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def datetime_to_ns(value: datetime) -> int:
    """Convert an aware datetime to integer Unix nanoseconds without float loss."""
    if value.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    delta = value.astimezone(UTC) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


def quotes_from_ticks(
    rows: Iterable[tuple[datetime, Decimal | None, Decimal | None, Decimal | None, Decimal | None]],
) -> tuple[Quote, ...]:
    """Build a strictly increasing quote series from ``quote_ticks`` rows.

    Duplicate timestamps keep the last row, matching ``quote_window``'s
    latest-wins behavior. Missing fields are data errors, not fillable quotes.
    """
    by_ts: dict[int, Quote] = {}
    for observed_at, bid, ask, bid_size, ask_size in rows:
        if bid is None or ask is None or bid_size is None or ask_size is None:
            raise ValueError("quote tick has missing bid/ask/size")
        if bid_size <= 0 or ask_size <= 0:
            raise ValueError("quote tick has non-positive size")
        ts_ns = datetime_to_ns(observed_at)
        by_ts[ts_ns] = Quote(
            ts_ns=ts_ns,
            bid=bid,
            ask=ask,
            bid_size=bid_size,
            ask_size=ask_size,
        )
    return tuple(by_ts[key] for key in sorted(by_ts))
