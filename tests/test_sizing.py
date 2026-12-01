from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime

import pytest

from polyweather.execution import (
    OrderPlan,
    OrderPolicy,
    SizingPolicy,
    kelly_fraction,
    plan_buy_order,
    size_order,
)


def _planner(
    *,
    probability_lcb: float = 0.6,
    fee_rate: float = 0.0,
    asks: list[tuple[float, float]] | None = None,
    min_edge: float = 0.0,
    max_depth_fraction: float = 0.10,
    max_impact_ticks: int = 100,
) -> Callable[[float], OrderPlan | None]:
    """Return a plan builder used for both the probe and the resized fill."""
    ladder = asks if asks is not None else [(0.5, 1000.0)]

    def build(max_shares: float) -> OrderPlan | None:
        return plan_buy_order(
            prediction_id=7,
            event_id="event-1",
            target_date=date(2026, 11, 11),
            station_id="NYC",
            statistic="highest",
            market_id="market-1",
            token_id="token-yes",
            bracket_label="70-71",
            probability_lcb=probability_lcb,
            venue_min_order_size=5.0,
            asks=ladder,
            policy=OrderPolicy(
                max_shares=max_shares,
                min_order_size=5.0,
                min_edge=min_edge,
                fee_rate=fee_rate,
                max_depth_fraction=max_depth_fraction,
                max_impact_ticks=max_impact_ticks,
            ),
            tick_size=0.01,
            config_hash="config-a",
            created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
        )

    return build


def _size(
    planner: Callable[[float], OrderPlan | None],
    *,
    probability: float = 0.6,
    probe: float = 1000.0,
    policy: SizingPolicy | None = None,
) -> float:
    plan = planner(probe)
    assert plan is not None
    return size_order(
        plan,
        policy if policy is not None else SizingPolicy(bankroll=1000.0, fraction=0.25),
        probability=probability,
        replan=planner,
    )


def test_kelly_fraction_matches_binary_formula() -> None:
    assert kelly_fraction(0.6, 0.5) == pytest.approx(0.2)
    assert kelly_fraction(0.5, 0.5) == 0.0
    assert kelly_fraction(0.4, 0.5) == 0.0
    assert kelly_fraction(0.9, 0.0) == 0.0
    assert kelly_fraction(0.9, 1.0) == 0.0


def test_kelly_fraction_rejects_invalid_probability() -> None:
    with pytest.raises(ValueError, match="probability"):
        kelly_fraction(1.01, 0.5)


def test_size_order_uses_cost_basis_kelly() -> None:
    # f* = 0.2, wager = 1000 * 0.25 * 0.2 = $50, shares = 50 / 0.5 = 100.
    assert _size(_planner()) == pytest.approx(100.0)


def test_size_order_sizes_with_the_point_probability_not_the_bound() -> None:
    """p_lcb only gates the edge; the wager uses the model's point estimate."""
    planner = _planner(probability_lcb=0.55, min_edge=0.02)
    # p = 0.6 at unit cost 0.5 is f* = 0.2 -> 100 shares.
    assert _size(planner, probability=0.6) == pytest.approx(100.0)
    # Sizing on the bound instead would be f* = 0.1 -> 50 shares.
    assert _size(planner, probability=0.55) == pytest.approx(50.0)


def test_size_order_uses_the_unit_cost_of_the_final_size() -> None:
    """A deep ladder must not size off the maximum-size probe fill."""
    asks = [(0.5, 100.0), (0.6, 1000.0)]
    planner = _planner(asks=asks, max_depth_fraction=1.0)
    # The probe averages 0.591 and would size to ~9 shares; at the final size
    # the ladder only pays 0.50, so full Kelly is 100 shares.
    assert _size(planner, probe=1100.0) == pytest.approx(100.0)


def test_size_order_never_wagers_more_than_the_final_size_supports() -> None:
    asks = [(0.5, 40.0), (0.55, 40.0), (0.6, 1000.0)]
    planner = _planner(asks=asks, max_depth_fraction=1.0)
    shares = _size(planner, probability=0.65, probe=1080.0)
    resized = planner(shares)
    assert resized is not None
    unit_cost = resized.expected_fill.average_price + resized.expected_fill.fee_per_share
    fraction = kelly_fraction(0.65, unit_cost)
    wager = 1000.0 * 0.25 * fraction
    assert shares * unit_cost <= wager + 1e-9


def test_size_order_applies_multiplier_and_share_cap() -> None:
    assert _size(
        _planner(),
        policy=SizingPolicy(bankroll=1000.0, fraction=0.25, multiplier=0.5),
    ) == pytest.approx(50.0)
    assert _size(
        _planner(),
        policy=SizingPolicy(bankroll=1000.0, fraction=0.25, max_shares=40.0),
    ) == pytest.approx(40.0)


def test_size_order_never_exceeds_probe_fill() -> None:
    assert _size(_planner(), probe=30.0) == pytest.approx(30.0)


def test_size_order_returns_zero_below_venue_minimum() -> None:
    assert _size(
        _planner(),
        policy=SizingPolicy(bankroll=1.0, fraction=0.25),
    ) == 0.0


def test_size_order_accounts_for_fee_in_unit_cost() -> None:
    assert _size(_planner(fee_rate=0.05)) < 100.0


def test_size_order_returns_zero_when_the_resized_ladder_is_not_executable() -> None:
    planner = _planner()

    def empty_replan(_shares: float) -> OrderPlan | None:
        return None

    plan = planner(1000.0)
    assert plan is not None
    assert size_order(
        plan,
        SizingPolicy(bankroll=1000.0, fraction=0.25),
        probability=0.6,
        replan=empty_replan,
    ) == 0.0


def test_size_order_returns_zero_without_edge() -> None:
    assert _size(_planner(), probability=0.5) == 0.0


def test_size_order_does_not_mutate_the_probe_plan() -> None:
    planner = _planner(asks=[(0.5, 100.0), (0.6, 1000.0)], max_depth_fraction=1.0)
    plan = planner(1100.0)
    assert plan is not None
    assert size_order(
        plan,
        SizingPolicy(bankroll=1000.0, fraction=0.25),
        probability=0.6,
        replan=planner,
    ) == pytest.approx(100.0)
    assert plan.intent.quantity == pytest.approx(1100.0)
    assert plan.expected_fill.shares == pytest.approx(1100.0)


def test_sizing_policy_validates_bounds() -> None:
    with pytest.raises(ValueError, match="bankroll"):
        SizingPolicy(bankroll=0.0)
    with pytest.raises(ValueError, match="fraction"):
        SizingPolicy(bankroll=1000.0, fraction=0.0)
    with pytest.raises(ValueError, match="multiplier"):
        SizingPolicy(bankroll=1000.0, multiplier=1.1)
    with pytest.raises(ValueError, match="max_shares"):
        SizingPolicy(bankroll=1000.0, max_shares=0.0)
