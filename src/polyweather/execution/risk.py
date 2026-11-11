"""Pre-trade risk gate for order plans.

This is deliberately a pure policy layer: the caller supplies current
exposures and open events, and receives an approval or a resized quantity. It
does not place orders, persist positions, or infer capital from shadow rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date

from polyweather.execution.orders import floor_shares
from polyweather.execution.strategy import OrderPlan


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """Absolute limits derived from bankroll/fractions by the caller."""

    max_order_notional: float
    max_event_notional: float
    max_station_notional: float
    max_total_notional: float
    max_open_events: int
    min_edge: float
    min_order_size: float
    max_daily_loss: float | None = None
    max_drawdown_fraction: float | None = None

    def __post_init__(self) -> None:
        for name in (
            "max_order_notional",
            "max_event_notional",
            "max_station_notional",
            "max_total_notional",
        ):
            if getattr(self, name) <= 0.0:
                raise ValueError(f"{name} must be positive")
        if self.max_open_events < 0:
            raise ValueError("max_open_events must be non-negative")
        if self.min_edge < 0.0:
            raise ValueError("min_edge must be non-negative")
        if self.min_order_size <= 0.0:
            raise ValueError("min_order_size must be positive")
        if self.max_daily_loss is not None and self.max_daily_loss <= 0.0:
            raise ValueError("max_daily_loss must be positive")
        if self.max_drawdown_fraction is not None and not (0.0 < self.max_drawdown_fraction <= 1.0):
            raise ValueError("max_drawdown_fraction must be in (0, 1]")


@dataclass(frozen=True, slots=True)
class RiskState:
    """Current portfolio exposure and realized performance."""

    event_notional: Mapping[str, float] = field(default_factory=dict)
    station_notional: Mapping[str, float] = field(default_factory=dict)
    total_notional: float = 0.0
    open_events: frozenset[str] = frozenset()
    realized_pnl_today: float = 0.0
    drawdown_fraction: float = 0.0
    halted: bool = False

    def __post_init__(self) -> None:
        if self.total_notional < 0.0:
            raise ValueError("total_notional must be non-negative")
        if any(value < 0.0 for value in self.event_notional.values()):
            raise ValueError("event notionals must be non-negative")
        if any(value < 0.0 for value in self.station_notional.values()):
            raise ValueError("station notionals must be non-negative")
        if not 0.0 <= self.drawdown_fraction <= 1.0:
            raise ValueError("drawdown_fraction must be in [0, 1]")


@dataclass(frozen=True, slots=True)
class RiskDecision:
    allowed: bool
    approved_quantity: float
    approved_notional: float
    event_key: str
    station_key: str
    reason: str


def make_event_key(
    event_id: str | None,
    station_id: str,
    statistic: str,
    target_date: date,
) -> str:
    if event_id:
        return event_id
    return f"{station_id}|{statistic}|{target_date.isoformat()}"


def make_station_key(station_id: str, target_date: date) -> str:
    return f"{station_id}|{target_date.isoformat()}"


def order_event_key(plan: OrderPlan) -> str:
    return make_event_key(
        plan.event_id,
        plan.station_id,
        plan.statistic,
        plan.target_date,
    )


def order_station_key(plan: OrderPlan) -> str:
    return make_station_key(plan.station_id, plan.target_date)


def _reject(plan: OrderPlan, reason: str) -> RiskDecision:
    return RiskDecision(
        allowed=False,
        approved_quantity=0.0,
        approved_notional=0.0,
        event_key=order_event_key(plan),
        station_key=order_station_key(plan),
        reason=reason,
    )


def evaluate_order(
    plan: OrderPlan,
    limits: RiskLimits,
    state: RiskState,
) -> RiskDecision:
    """Approve, resize, or reject a candidate before it can be submitted."""
    event_key = order_event_key(plan)
    station_key = order_station_key(plan)

    if state.halted:
        return _reject(plan, "halted")
    if limits.max_daily_loss is not None and state.realized_pnl_today <= -limits.max_daily_loss:
        return _reject(plan, "daily_loss_limit")
    if (
        limits.max_drawdown_fraction is not None
        and state.drawdown_fraction >= limits.max_drawdown_fraction
    ):
        return _reject(plan, "drawdown_limit")
    if plan.expected_edge < limits.min_edge:
        return _reject(plan, "edge_below_min")
    if event_key in state.open_events:
        return _reject(plan, "event_already_open")
    if len(state.open_events) >= limits.max_open_events:
        return _reject(plan, "max_open_events")

    price = plan.intent.limit_price
    requested_quantity = plan.intent.quantity
    requested_notional = price * requested_quantity
    event_remaining = limits.max_event_notional - state.event_notional.get(event_key, 0.0)
    station_remaining = limits.max_station_notional - state.station_notional.get(station_key, 0.0)
    total_remaining = limits.max_total_notional - state.total_notional
    available_notional = min(
        requested_notional,
        limits.max_order_notional,
        event_remaining,
        station_remaining,
        total_remaining,
    )
    if available_notional <= 0.0:
        return _reject(plan, "exposure_cap")

    approved_quantity = floor_shares(min(requested_quantity, available_notional / price))
    minimum_size = max(limits.min_order_size, plan.min_order_size)
    if approved_quantity < minimum_size:
        return _reject(plan, "below_min_order_size")
    approved_notional = approved_quantity * price
    reason = "approved" if approved_quantity >= requested_quantity else "approved_resized"
    return RiskDecision(
        allowed=True,
        approved_quantity=approved_quantity,
        approved_notional=approved_notional,
        event_key=event_key,
        station_key=station_key,
        reason=reason,
    )


def apply_risk_decision(
    state: RiskState,
    plan: OrderPlan,
    decision: RiskDecision,
) -> RiskState:
    """Return the next exposure state after a successful approval."""
    if not decision.allowed:
        return state
    event_notional = dict(state.event_notional)
    station_notional = dict(state.station_notional)
    event_notional[decision.event_key] = (
        event_notional.get(decision.event_key, 0.0) + decision.approved_notional
    )
    station_notional[decision.station_key] = (
        station_notional.get(decision.station_key, 0.0) + decision.approved_notional
    )
    return replace(
        state,
        event_notional=event_notional,
        station_notional=station_notional,
        total_notional=state.total_notional + decision.approved_notional,
        open_events=state.open_events | {decision.event_key},
    )
