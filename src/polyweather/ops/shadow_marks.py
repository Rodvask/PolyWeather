"""Indicative mark-to-market for open paper positions.

Marks use the latest stored YES best bid at or before the cutoff. A missing
book is not a zero mark: it is counted as unpriced. Marks older than the
configured maximum age are reported but excluded from the fresh aggregate.
This is a reporting surface only; risk continues to use cost basis.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from polyweather.domain.shadow import ShadowPnl, ShadowPosition


@dataclass(frozen=True, slots=True)
class ShadowMarksSummary:
    as_of: datetime
    open_positions: int
    priced_positions: int
    marked_positions: int
    stale_positions: int
    unpriced_positions: int
    cost: float
    fees: float
    marked_cost: float
    marked_fees: float
    market_value: float
    unrealized_pnl: float
    realized_pnl: float
    oldest_mark: datetime | None
    newest_mark: datetime | None


def mark_age_seconds(position: ShadowPosition, *, as_of: datetime) -> float | None:
    """Return the mark age, or ``None`` when the position has no mark."""
    if position.mark_observed_at is None:
        return None
    return (as_of - position.mark_observed_at).total_seconds()


def mark_state(
    position: ShadowPosition,
    *,
    as_of: datetime,
    max_book_age_seconds: int,
) -> str:
    """Classify a position as fresh, stale, or unpriced."""
    age = mark_age_seconds(position, as_of=as_of)
    if position.mark_bid is None or age is None:
        return "unpriced"
    if age < 0:
        raise ValueError("mark_observed_at must not be after as_of")
    if age > max_book_age_seconds:
        return "stale"
    return "fresh"


def summarize_shadow_marks(
    positions: Iterable[ShadowPosition],
    pnls: Iterable[ShadowPnl],
    *,
    as_of: datetime,
    max_book_age_seconds: int = 3600,
) -> ShadowMarksSummary:
    """Aggregate fresh best-bid marks without imputing missing prices."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    if max_book_age_seconds <= 0:
        raise ValueError("max_book_age_seconds must be positive")

    open_positions = list(positions)
    priced: list[ShadowPosition] = []
    fresh: list[ShadowPosition] = []
    stale_count = 0
    for position in open_positions:
        state = mark_state(
            position,
            as_of=as_of,
            max_book_age_seconds=max_book_age_seconds,
        )
        if state == "unpriced":
            continue
        priced.append(position)
        if state == "stale":
            stale_count += 1
        else:
            fresh.append(position)
    marked_cost = sum(position.notional for position in fresh)
    marked_fees = sum(position.fee for position in fresh)
    market_value = sum(position.marked_value or 0.0 for position in fresh)
    return ShadowMarksSummary(
        as_of=as_of,
        open_positions=len(open_positions),
        priced_positions=len(priced),
        marked_positions=len(fresh),
        stale_positions=stale_count,
        unpriced_positions=len(open_positions) - len(priced),
        cost=sum(position.notional for position in open_positions),
        fees=sum(position.fee for position in open_positions),
        marked_cost=marked_cost,
        marked_fees=marked_fees,
        market_value=market_value,
        unrealized_pnl=market_value - marked_cost - marked_fees,
        realized_pnl=sum(pnl.pnl for pnl in pnls),
        oldest_mark=min(
            (position.mark_observed_at for position in priced),
            default=None,
        ),
        newest_mark=max(
            (position.mark_observed_at for position in priced),
            default=None,
        ),
    )
