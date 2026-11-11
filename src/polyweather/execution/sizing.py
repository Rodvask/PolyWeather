"""Fractional Kelly sizing for a planned binary BUY.

The wager is the cost basis (shares × effective unit cost), matching the
documented ``B × λ × f* × m_t`` formula. Shares are then ``wager / unit_cost``.
This module does not mutate a plan; callers rebuild the plan with the returned
share count so depth, fee and edge are evaluated at the actual size.
"""

from __future__ import annotations

from dataclasses import dataclass

from polyweather.execution.orders import floor_shares
from polyweather.execution.strategy import OrderPlan


@dataclass(frozen=True, slots=True)
class SizingPolicy:
    bankroll: float
    fraction: float = 0.25
    multiplier: float = 1.0
    max_shares: float | None = None

    def __post_init__(self) -> None:
        if self.bankroll <= 0.0:
            raise ValueError("bankroll must be positive")
        if not 0.0 < self.fraction <= 1.0:
            raise ValueError("fraction must be in (0, 1]")
        if not 0.0 <= self.multiplier <= 1.0:
            raise ValueError("multiplier must be in [0, 1]")
        if self.max_shares is not None and self.max_shares <= 0.0:
            raise ValueError("max_shares must be positive")


def kelly_fraction(probability_lcb: float, unit_cost: float) -> float:
    """Full-Kelly fraction of bankroll to wager, before λ/multiplier."""
    if not 0.0 <= probability_lcb <= 1.0:
        raise ValueError("probability_lcb must be in [0, 1]")
    if not 0.0 < unit_cost < 1.0:
        return 0.0
    return max(0.0, (probability_lcb - unit_cost) / (1.0 - unit_cost))


def size_order(plan: OrderPlan, policy: SizingPolicy) -> float:
    """Return a 2-decimal share count for the plan's expected fill.

    ``plan`` is a probe at the maximum allowed size. The caller must rebuild the
    order for the returned quantity before risk approval and submission.
    """
    unit_cost = plan.expected_fill.average_price + plan.expected_fill.fee_per_share
    fraction = kelly_fraction(plan.probability_lcb, unit_cost)
    wager = policy.bankroll * policy.fraction * fraction * policy.multiplier
    if wager <= 0.0:
        return 0.0
    shares = floor_shares(wager / unit_cost)
    shares = min(shares, plan.intent.quantity)
    if policy.max_shares is not None:
        shares = min(shares, floor_shares(policy.max_shares))
    if shares < plan.min_order_size:
        return 0.0
    return shares
