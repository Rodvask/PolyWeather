"""Single strategy-to-order planning path for paper, backtest, and live."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from polyweather.execution.orders import (
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
    client_order_id,
    floor_shares,
)
from polyweather.models.economics import PaperFill, paper_fill_asks


@dataclass(frozen=True, slots=True)
class OrderPolicy:
    max_shares: float
    min_order_size: float
    min_edge: float
    fee_rate: float
    max_price: float = 0.999
    max_depth_fraction: float = 0.10
    max_impact_ticks: int = 2

    def __post_init__(self) -> None:
        if self.max_shares <= 0.0:
            raise ValueError("max_shares must be positive")
        if self.min_order_size < 0.0:
            raise ValueError("min_order_size must be non-negative")
        if self.min_edge < 0.0:
            raise ValueError("min_edge must be non-negative")
        if self.fee_rate < 0.0:
            raise ValueError("fee_rate must be non-negative")
        if not 0.0 < self.max_price <= 1.0:
            raise ValueError("max_price must be in (0, 1]")
        if not 0.0 < self.max_depth_fraction <= 1.0:
            raise ValueError("max_depth_fraction must be in (0, 1]")
        if self.max_impact_ticks < 0:
            raise ValueError("max_impact_ticks must be non-negative")


@dataclass(frozen=True, slots=True)
class OrderPlan:
    prediction_id: int
    event_id: str | None
    target_date: date
    station_id: str
    statistic: str
    market_id: str
    token_id: str
    bracket_label: str
    probability_lcb: float
    config_hash: str
    min_order_size: float
    intent: OrderIntent
    expected_edge: float
    expected_fill: PaperFill
    visible_depth_total: float
    capacity_at_limit: float
    capacity_policy: float
    depth_within_impact: float
    best_bid: float | None
    mid: float | None


def _floor_tick(value: float, tick_size: float) -> float:
    if tick_size <= 0.0:
        raise ValueError("tick_size must be positive")
    return round(math.floor(value / tick_size + 1e-12) * tick_size, 10)


def plan_buy_order(
    *,
    prediction_id: int,
    event_id: str | None,
    target_date: date,
    station_id: str,
    statistic: str,
    market_id: str,
    token_id: str,
    bracket_label: str,
    probability_lcb: float,
    venue_min_order_size: float,
    asks: Iterable[tuple[float, float]],
    policy: OrderPolicy,
    tick_size: float,
    config_hash: str,
    created_at: datetime,
    best_bid: float | None = None,
    rejection_reasons: list[str] | None = None,
) -> OrderPlan | None:
    """Build the candidate BUY order later approved or rejected by risk.

    Price is capped by ``probability_lcb`` and rounded down to the venue tick.
    Quantity is capped by the visible depth and by ``policy.max_depth_fraction``
    of it, with a maximum price impact of ``policy.max_impact_ticks`` ticks from
    mid. The visible book must contain at least ``min_order_size`` shares at or
    below the limit after that cap. ``expected_edge`` is attached for the shared
    risk gate, and it is also enforced here: a fill whose conservative edge is
    below ``policy.min_edge`` returns no plan, so no caller can submit an order
    the policy would reject. Shadow reporting rebuilds that rejected fill with a
    zero-edge policy when it needs the ``NO_EDGE`` counterfactual.

    ``best_bid`` is optional for synthetic/one-sided books; without it the
    price-impact band is anchored at the best ask, which is a proxy rather than
    a mid estimate.

    When ``rejection_reasons`` is provided, the first reason for returning
    ``None`` is appended (for shadow diagnostics). Reasons are machine-readable:
    ``limit_nonpositive``, ``max_edge_below_min``, ``no_asks``,
    ``ask_above_limit``, ``depth_below_min``, ``fill_below_min`` and
    ``edge_below_min``.
    """
    if venue_min_order_size < 0.0:
        raise ValueError("venue_min_order_size must be non-negative")
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware")

    def reject(reason: str) -> None:
        if rejection_reasons is not None:
            rejection_reasons.append(reason)
        return None

    effective_min_order_size = max(policy.min_order_size, venue_min_order_size)
    limit_price = _floor_tick(
        min(policy.max_price, probability_lcb),
        tick_size,
    )
    if limit_price <= 0.0:
        return reject("limit_nonpositive")
    if probability_lcb <= policy.min_edge:
        return reject("max_edge_below_min")
    asks_list = [
        (float(price), float(size))
        for price, size in asks
        if price > 0.0 and size > 0.0
    ]
    if not asks_list:
        return reject("no_asks")
    best_ask = min(price for price, _ in asks_list)
    if best_ask > limit_price:
        return reject("ask_above_limit")
    visible_depth_total = sum(size for _, size in asks_list)
    mid = best_ask if best_bid is None else (best_bid + best_ask) / 2.0
    impact_ceiling = min(
        limit_price,
        mid + policy.max_impact_ticks * tick_size,
    )
    capacity_at_limit = sum(
        size for price, size in asks_list if price <= limit_price + 1e-12
    )
    depth_within_impact = sum(
        size for price, size in asks_list if price <= impact_ceiling + 1e-12
    )
    capacity_policy = min(
        policy.max_depth_fraction * visible_depth_total,
        capacity_at_limit,
        depth_within_impact,
    )
    quantity = floor_shares(min(policy.max_shares, capacity_policy))
    if quantity < effective_min_order_size:
        return reject("depth_below_min")
    fill = paper_fill_asks(
        asks_list,
        max_shares=quantity,
        max_price=limit_price,
        fee_rate=policy.fee_rate,
        min_order_size=effective_min_order_size,
    )
    if fill is None:
        return reject("fill_below_min")
    expected_edge = probability_lcb - fill.average_price - fill.fee_per_share
    if expected_edge < policy.min_edge:
        return reject("edge_below_min")
    intent = OrderIntent(
        client_order_id=client_order_id(
            prediction_id,
            token_id,
            config_hash,
            quantity,
        ),
        market_id=market_id,
        token_id=token_id,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        time_in_force=TimeInForce.IOC,
        limit_price=limit_price,
        quantity=quantity,
        created_at=created_at,
    )
    return OrderPlan(
        prediction_id=prediction_id,
        event_id=event_id,
        target_date=target_date,
        station_id=station_id,
        statistic=statistic,
        market_id=market_id,
        token_id=token_id,
        bracket_label=bracket_label,
        probability_lcb=probability_lcb,
        config_hash=config_hash,
        min_order_size=effective_min_order_size,
        intent=intent,
        expected_edge=expected_edge,
        expected_fill=fill,
        visible_depth_total=visible_depth_total,
        capacity_at_limit=capacity_at_limit,
        capacity_policy=capacity_policy,
        depth_within_impact=depth_within_impact,
        best_bid=best_bid,
        mid=mid,
    )
