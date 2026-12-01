"""Fractional Kelly sizing for a planned binary BUY.

The wager is the cost basis (shares × effective unit cost), matching the
documented ``B × λ × f* × m_t`` formula. Shares are then ``wager / unit_cost``.
This module does not mutate a plan; the caller supplies a builder that rebuilds
the plan at a candidate size, so the unit cost used for sizing is the fill cost
at the size actually returned instead of the maximum-size probe fill.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from polyweather.execution.orders import floor_shares
from polyweather.execution.strategy import OrderPlan

# Sizing is a fixed-point problem: the unit cost depends on the share count and
# the share count on the unit cost. The cost is monotonically non-decreasing in
# size (deeper levels pay more), so a few rounds converge; the final clamp then
# guarantees the returned size is affordable at its own fill cost.
_SIZE_ROUNDS = 4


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


def kelly_fraction(probability: float, unit_cost: float) -> float:
    """Full-Kelly fraction of bankroll to wager, before λ/multiplier."""
    if not 0.0 <= probability <= 1.0:
        raise ValueError("probability must be in [0, 1]")
    if not 0.0 < unit_cost < 1.0:
        return 0.0
    return max(0.0, (probability - unit_cost) / (1.0 - unit_cost))


def _unit_cost(plan: OrderPlan) -> float:
    return plan.expected_fill.average_price + plan.expected_fill.fee_per_share


def _wager(policy: SizingPolicy, unit_cost: float, probability: float) -> float:
    fraction = kelly_fraction(probability, unit_cost)
    return policy.bankroll * policy.fraction * fraction * policy.multiplier


def _shares(policy: SizingPolicy, unit_cost: float, probability: float, cap: float) -> float:
    wager = _wager(policy, unit_cost, probability)
    if wager <= 0.0:
        return 0.0
    return floor_shares(min(wager / unit_cost, cap))


def size_order(
    plan: OrderPlan,
    policy: SizingPolicy,
    *,
    probability: float,
    replan: Callable[[float], OrderPlan | None],
) -> float:
    """Return a 2-decimal share count for the plan's expected fill.

    ``plan`` is a probe at the maximum allowed size, so its fill cost is the
    worst case. It may be a below-gate diagnostic plan: the maximum-size fill is
    the worst fill on the ladder, so the configured ``min_edge`` must be applied
    to the resized plan, not to the probe (``scripts/preflight_orders.py`` does
    that). ``probability`` is the model's point estimate; the conservative bound
    only gates the edge inside ``plan_buy_order``. ``replan`` rebuilds the order
    at a candidate share count and must return ``None`` when that size is not
    executable. The caller rebuilds the order for the returned quantity before
    risk approval and submission.
    """
    probe_cost = _unit_cost(plan)
    if probe_cost <= 0.0:
        return 0.0
    cap = plan.intent.quantity
    shares = _shares(policy, probe_cost, probability, cap)
    if shares <= 0.0:
        return 0.0
    for _ in range(_SIZE_ROUNDS):
        resized = replan(shares)
        if resized is None:
            return 0.0
        cost = _unit_cost(resized)
        if cost <= 0.0:
            return 0.0
        candidate = _shares(policy, cost, probability, cap)
        if candidate == shares:
            break
        shares = candidate
    # Final clamp: size the wager with the fill cost of the returned size.
    resized = replan(shares)
    if resized is None:
        return 0.0
    cost = _unit_cost(resized)
    if cost <= 0.0:
        return 0.0
    shares = min(shares, _shares(policy, cost, probability, cap))
    if policy.max_shares is not None:
        shares = min(shares, floor_shares(policy.max_shares))
    if shares < plan.min_order_size:
        return 0.0
    return shares
