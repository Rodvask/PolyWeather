from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from polyweather.execution import (
    OrderPolicy,
    SizingPolicy,
    kelly_fraction,
    plan_buy_order,
    size_order,
)


def _plan(
    *,
    probability_lcb: float = 0.6,
    max_shares: float = 1000.0,
    fee_rate: float = 0.0,
    asks: list[tuple[float, float]] | None = None,
):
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
        asks=asks if asks is not None else [(0.5, 1000.0)],
        policy=OrderPolicy(
            max_shares=max_shares,
            min_order_size=5.0,
            min_edge=0.0,
            fee_rate=fee_rate,
        ),
        tick_size=0.01,
        config_hash="config-a",
        created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    )


def test_kelly_fraction_matches_binary_formula() -> None:
    assert kelly_fraction(0.6, 0.5) == pytest.approx(0.2)
    assert kelly_fraction(0.5, 0.5) == 0.0
    assert kelly_fraction(0.4, 0.5) == 0.0
    assert kelly_fraction(0.9, 0.0) == 0.0
    assert kelly_fraction(0.9, 1.0) == 0.0


def test_kelly_fraction_rejects_invalid_probability() -> None:
    with pytest.raises(ValueError, match="probability_lcb"):
        kelly_fraction(1.01, 0.5)


def test_size_order_uses_cost_basis_kelly() -> None:
    plan = _plan()
    assert plan is not None
    policy = SizingPolicy(bankroll=1000.0, fraction=0.25)
    # f* = 0.2, wager = 1000 * 0.25 * 0.2 = $50, shares = 50 / 0.5 = 100.
    assert size_order(plan, policy) == pytest.approx(100.0)


def test_size_order_applies_multiplier_and_share_cap() -> None:
    plan = _plan()
    assert plan is not None
    assert size_order(
        plan,
        SizingPolicy(bankroll=1000.0, fraction=0.25, multiplier=0.5),
    ) == pytest.approx(50.0)
    assert size_order(
        plan,
        SizingPolicy(bankroll=1000.0, fraction=0.25, max_shares=40.0),
    ) == pytest.approx(40.0)


def test_size_order_never_exceeds_probe_fill() -> None:
    plan = _plan(max_shares=30.0)
    assert plan is not None
    assert size_order(plan, SizingPolicy(bankroll=1000.0, fraction=0.25)) == pytest.approx(30.0)


def test_size_order_returns_zero_below_venue_minimum() -> None:
    plan = _plan()
    assert plan is not None
    assert size_order(plan, SizingPolicy(bankroll=1.0, fraction=0.25)) == 0.0


def test_size_order_accounts_for_fee_in_unit_cost() -> None:
    plan = _plan(fee_rate=0.05)
    assert plan is not None
    assert size_order(plan, SizingPolicy(bankroll=1000.0, fraction=0.25)) < 100.0


def test_sizing_policy_validates_bounds() -> None:
    with pytest.raises(ValueError, match="bankroll"):
        SizingPolicy(bankroll=0.0)
    with pytest.raises(ValueError, match="fraction"):
        SizingPolicy(bankroll=1000.0, fraction=0.0)
    with pytest.raises(ValueError, match="multiplier"):
        SizingPolicy(bankroll=1000.0, multiplier=1.1)
    with pytest.raises(ValueError, match="max_shares"):
        SizingPolicy(bankroll=1000.0, max_shares=0.0)
