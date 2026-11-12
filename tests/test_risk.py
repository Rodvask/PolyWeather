from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from polyweather.execution import OrderIntent, OrderPlan, OrderSide, OrderType, TimeInForce
from polyweather.execution.risk import (
    RiskLimits,
    RiskState,
    apply_risk_decision,
    evaluate_order,
)
from polyweather.models.economics import PaperFill


def _plan(
    *,
    event_id: str | None = "event-1",
    station_id: str = "NYC",
    target_date: date = date(2026, 11, 11),
    quantity: float = 20.0,
    limit_price: float = 0.5,
    expected_edge: float = 0.10,
) -> OrderPlan:
    intent = OrderIntent(
        client_order_id="pw-test",
        market_id="market-1",
        token_id="token-yes",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        time_in_force=TimeInForce.IOC,
        limit_price=limit_price,
        quantity=quantity,
        created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    )
    fill = PaperFill(
        shares=quantity,
        notional=quantity * limit_price,
        fee=0.0,
        average_price=limit_price,
        levels=1,
    )
    return OrderPlan(
        prediction_id=1,
        event_id=event_id,
        target_date=target_date,
        station_id=station_id,
        statistic="highest",
        market_id="market-1",
        token_id="token-yes",
        bracket_label="70-71",
        probability_lcb=0.60,
        config_hash="config-a",
        min_order_size=5.0,
        intent=intent,
        expected_edge=expected_edge,
        expected_fill=fill,
        visible_depth_total=quantity,
        capacity_at_limit=quantity,
        capacity_policy=quantity,
        depth_within_impact=quantity,
        best_bid=limit_price,
        mid=limit_price,
    )


def _limits(**overrides: float | int) -> RiskLimits:
    values: dict[str, float | int] = {
        "max_order_notional": 100.0,
        "max_event_notional": 100.0,
        "max_station_notional": 100.0,
        "max_total_notional": 100.0,
        "max_open_events": 5,
        "min_edge": 0.05,
        "min_order_size": 5.0,
    }
    values.update(overrides)
    return RiskLimits(**values)  # type: ignore[arg-type]


def test_risk_approves_within_all_limits() -> None:
    decision = evaluate_order(_plan(), _limits(), RiskState())
    assert decision.allowed is True
    assert decision.approved_quantity == pytest.approx(20.0)
    assert decision.approved_notional == pytest.approx(10.0)
    assert decision.reason == "approved"


def test_risk_resizes_to_per_order_cap() -> None:
    decision = evaluate_order(_plan(), _limits(max_order_notional=5.0), RiskState())
    assert decision.allowed is True
    assert decision.approved_quantity == pytest.approx(10.0)
    assert decision.approved_notional == pytest.approx(5.0)
    assert decision.reason == "approved_resized"


def test_risk_resizes_to_event_cap() -> None:
    decision = evaluate_order(_plan(), _limits(max_event_notional=8.0), RiskState())
    assert decision.allowed is True
    assert decision.approved_quantity == pytest.approx(16.0)
    assert decision.approved_notional == pytest.approx(8.0)


def test_risk_rejects_below_edge() -> None:
    decision = evaluate_order(_plan(expected_edge=0.01), _limits(), RiskState())
    assert decision.allowed is False
    assert decision.reason == "edge_below_min"


def test_risk_rejects_existing_event_and_event_limit() -> None:
    state = RiskState(open_events=frozenset({"event-1"}))
    assert evaluate_order(_plan(), _limits(), state).reason == "event_already_open"
    state = RiskState(open_events=frozenset({"event-0"}))
    decision = evaluate_order(_plan(event_id="event-1"), _limits(max_open_events=1), state)
    assert decision.reason == "max_open_events"


def test_risk_rejects_when_cap_leaves_less_than_minimum_size() -> None:
    state = RiskState(event_notional={"event-1": 98.0})
    decision = evaluate_order(_plan(), _limits(), state)
    assert decision.allowed is False
    assert decision.reason == "below_min_order_size"


def test_risk_rejects_station_cap() -> None:
    state = RiskState(station_notional={"NYC|2026-11-11": 99.0})
    decision = evaluate_order(_plan(), _limits(), state)
    assert decision.allowed is False
    assert decision.reason == "below_min_order_size"


def test_risk_floors_approved_quantity_to_share_precision() -> None:
    plan = _plan(quantity=20.009)
    decision = evaluate_order(plan, _limits(), RiskState())
    assert decision.allowed is True
    assert decision.approved_quantity == pytest.approx(20.0)
    assert decision.approved_notional == pytest.approx(10.0)


def test_risk_resize_cannot_go_below_plan_venue_minimum() -> None:
    plan = _plan(quantity=30.0)
    plan = replace(plan, min_order_size=25.0)
    decision = evaluate_order(plan, _limits(max_order_notional=10.0), RiskState())
    assert decision.allowed is False
    assert decision.reason == "below_min_order_size"


def test_apply_risk_decision_updates_all_exposures() -> None:
    plan = _plan()
    decision = evaluate_order(plan, _limits(), RiskState())
    state = apply_risk_decision(RiskState(), plan, decision)
    assert state.total_notional == pytest.approx(10.0)
    assert state.event_notional == {"event-1": pytest.approx(10.0)}
    assert state.station_notional == {"NYC|2026-11-11": pytest.approx(10.0)}
    assert state.open_events == {"event-1"}


def test_rejected_decision_does_not_change_state() -> None:
    plan = _plan(expected_edge=0.01)
    state = RiskState()
    decision = evaluate_order(plan, _limits(), state)
    assert apply_risk_decision(state, plan, decision) is state


def test_apply_risk_decision_preserves_performance_state() -> None:
    state = RiskState(realized_pnl_today=-5.0, drawdown_fraction=0.04)
    plan = _plan()
    decision = evaluate_order(plan, _limits(), state)
    updated = apply_risk_decision(state, plan, decision)
    assert updated.realized_pnl_today == pytest.approx(-5.0)
    assert updated.drawdown_fraction == pytest.approx(0.04)


def test_risk_rejects_halted_state() -> None:
    decision = evaluate_order(_plan(), _limits(), RiskState(halted=True))
    assert decision.allowed is False
    assert decision.reason == "halted"


def test_risk_rejects_daily_loss_at_limit() -> None:
    limits = _limits(max_daily_loss=20.0)
    assert (
        evaluate_order(
            _plan(),
            limits,
            RiskState(realized_pnl_today=-20.0),
        ).reason
        == "daily_loss_limit"
    )
    assert evaluate_order(
        _plan(),
        limits,
        RiskState(realized_pnl_today=-19.99),
    ).allowed


def test_risk_rejects_drawdown_at_limit() -> None:
    limits = _limits(max_drawdown_fraction=0.10)
    assert (
        evaluate_order(
            _plan(),
            limits,
            RiskState(drawdown_fraction=0.10),
        ).reason
        == "drawdown_limit"
    )
    assert evaluate_order(
        _plan(),
        limits,
        RiskState(drawdown_fraction=0.099),
    ).allowed


def test_risk_kill_limits_validate_bounds() -> None:
    with pytest.raises(ValueError, match="max_daily_loss"):
        _limits(max_daily_loss=0.0)
    with pytest.raises(ValueError, match="max_drawdown_fraction"):
        _limits(max_drawdown_fraction=1.1)
    with pytest.raises(ValueError, match="drawdown_fraction"):
        RiskState(drawdown_fraction=1.1)
