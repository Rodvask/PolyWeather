"""Pure L2 capacity and book-gap aggregation.

Capacity is the visible ask depth at or below a limit. It is a snapshot
property, not a fill model: it does not account for queue position, hidden
liquidity, or price impact across the sweep. Book gaps are measured per token
between stored snapshots so a slow collector cannot look like deep liquidity.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

THRESHOLDS = (5, 10, 25, 50, 100)


@dataclass(frozen=True, slots=True)
class CapacityBook:
    token_id: str
    observed_at: datetime
    station: str
    kind: str
    version: str
    best_ask: float | None
    top_depth: float
    asks: tuple[tuple[float, float], ...]
    best_bid: float | None = None
    tick_size: float = 0.01


def depth_at_price(
    asks: Iterable[tuple[float, float]],
    *,
    max_price: float,
) -> tuple[float, int]:
    """Return visible ask depth and level count at or below ``max_price``."""
    if not 0.0 < max_price <= 1.0:
        raise ValueError("max_price must be in (0, 1]")
    depth = 0.0
    levels = 0
    for price, size in asks:
        if price <= 0.0 or size <= 0.0 or price > max_price:
            continue
        depth += size
        levels += 1
    return depth, levels


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def _gap_summary(gaps: list[float]) -> dict[str, float | int]:
    return {
        "n_gaps": len(gaps),
        "p50_s": _percentile(gaps, 0.50) or 0.0,
        "p95_s": _percentile(gaps, 0.95) or 0.0,
        "p99_s": _percentile(gaps, 0.99) or 0.0,
        "max_s": max(gaps, default=0.0),
        "gt_5s": sum(gap > 5.0 for gap in gaps),
        "gt_120s": sum(gap > 120.0 for gap in gaps),
    }


def _summarize_group(
    books: list[CapacityBook],
    *,
    max_price: float,
    min_order_size: float,
    max_impact_ticks: float,
) -> dict[str, object]:
    capacities: list[float] = []
    top_depths: list[float] = []
    limits: list[float] = []
    levels: list[int] = []
    no_ask = 0
    times_by_token: dict[str, list[datetime]] = defaultdict(list)
    for book in books:
        times_by_token[book.token_id].append(book.observed_at)
        if book.best_ask is None:
            no_ask += 1
            continue
        mid = (
            book.best_ask
            if book.best_bid is None
            else (book.best_bid + book.best_ask) / 2.0
        )
        limit = min(max_price, mid + max_impact_ticks * book.tick_size)
        depth, level_count = depth_at_price(book.asks, max_price=limit)
        capacities.append(depth)
        top_depths.append(book.top_depth)
        limits.append(limit)
        levels.append(level_count)

    gaps: list[float] = []
    for times in times_by_token.values():
        ordered = sorted(set(times))
        gaps.extend(
            (right - left).total_seconds()
            for left, right in zip(ordered, ordered[1:], strict=False)
        )
    return {
        "books": len(books),
        "tokens": len(times_by_token),
        "priced_books": len(capacities),
        "no_ask_books": no_ask,
        "capacity_p50": _percentile(capacities, 0.50),
        "capacity_p90": _percentile(capacities, 0.90),
        "capacity_p95": _percentile(capacities, 0.95),
        "capacity_max": max(capacities, default=None),
        "limit_p50": _percentile(limits, 0.50),
        "limit_p95": _percentile(limits, 0.95),
        "top_depth_p50": _percentile(top_depths, 0.50),
        "top_depth_p95": _percentile(top_depths, 0.95),
        "levels_p50": _percentile([float(value) for value in levels], 0.50),
        "thresholds": {
            str(threshold): sum(capacity >= threshold for capacity in capacities)
            for threshold in THRESHOLDS
        },
        "min_order_size": min_order_size,
        "min_order_books": sum(capacity >= min_order_size for capacity in capacities),
        "rest_book_gaps": _gap_summary(gaps),
    }


def summarize_capacity(
    books: Iterable[CapacityBook],
    *,
    max_price: float,
    min_order_size: float = 5.0,
    max_impact_ticks: float = 2.0,
) -> dict[str, object]:
    """Return global and grouped capacity/gap distributions."""
    if not 0.0 < max_price <= 1.0:
        raise ValueError("max_price must be in (0, 1]")
    if min_order_size <= 0.0:
        raise ValueError("min_order_size must be positive")
    if max_impact_ticks < 0.0:
        raise ValueError("max_impact_ticks must be non-negative")
    book_list = list(books)
    by_station: dict[str, list[CapacityBook]] = defaultdict(list)
    by_kind: dict[str, list[CapacityBook]] = defaultdict(list)
    for book in book_list:
        by_station[book.station].append(book)
        by_kind[book.kind].append(book)
    overall = _summarize_group(
        book_list,
        max_price=max_price,
        min_order_size=min_order_size,
        max_impact_ticks=max_impact_ticks,
    )
    return {
        "max_price": max_price,
        "max_impact_ticks": max_impact_ticks,
        "overall": overall,
        "by_station": {
            station: _summarize_group(
                group,
                max_price=max_price,
                min_order_size=min_order_size,
                max_impact_ticks=max_impact_ticks,
            )
            for station, group in sorted(by_station.items())
        },
        "by_kind": {
            kind: _summarize_group(
                group,
                max_price=max_price,
                min_order_size=min_order_size,
                max_impact_ticks=max_impact_ticks,
            )
            for kind, group in sorted(by_kind.items())
        },
    }
