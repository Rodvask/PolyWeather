from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from polyweather.execution import (
    OrderPolicy,
    execute_paper,
    plan_buy_order,
)
from polyweather.models.economics import paper_fill_asks


def _plan(**overrides: object):
    values: dict[str, object] = {
        "prediction_id": 7,
        "event_id": "event-1",
        "target_date": date(2026, 11, 11),
        "station_id": "NYC",
        "statistic": "highest",
        "market_id": "market-1",
        "token_id": "token-yes",
        "bracket_label": "70-71",
        "probability_lcb": 0.597,
        "venue_min_order_size": 5.0,
        "asks": [(0.52, 20.0), (0.51, 10.0)],
        "policy": OrderPolicy(
            max_shares=20.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_depth_fraction=1.0,
        ),
        "tick_size": 0.01,
        "config_hash": "config-a",
        "created_at": datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    }
    values.update(overrides)
    return plan_buy_order(**values)  # type: ignore[arg-type]


def test_plan_builds_tick_rounded_ioc_intent_and_paper_executes_it() -> None:
    plan = _plan()
    assert plan is not None
    assert plan.intent.limit_price == pytest.approx(0.59)
    assert plan.intent.quantity == 20.0
    assert plan.intent.side == "BUY"
    assert plan.intent.order_type == "LIMIT"
    assert plan.intent.time_in_force == "IOC"
    assert plan.intent.client_order_id.startswith("pw-")
    assert plan.expected_edge == pytest.approx(0.0695125, abs=1e-8)

    execution = execute_paper(
        plan,
        [(0.52, 20.0), (0.51, 10.0)],
        fee_rate=0.05,
        min_order_size=5.0,
    )
    assert execution is not None
    assert execution.fill.shares == 20.0
    assert execution.fill.average_price == pytest.approx(0.515)
    assert execution.net_edge == pytest.approx(plan.expected_edge)


def test_plan_rejects_when_no_ask_is_at_or_below_limit() -> None:
    plan = _plan(probability_lcb=0.53, asks=[(0.531, 20.0)], tick_size=0.001)
    assert plan is None


def test_plan_enforces_min_edge() -> None:
    """A candidate below the edge gate must not become an order plan."""
    reasons: list[str] = []
    assert (
        _plan(probability_lcb=0.54, asks=[(0.52, 20.0)], rejection_reasons=reasons)
        is None
    )
    assert reasons == ["edge_below_min"]


def test_plan_accepts_edge_exactly_at_the_gate() -> None:
    zero_fee = OrderPolicy(
        max_shares=20.0,
        min_order_size=5.0,
        min_edge=0.25,
        fee_rate=0.0,
        max_depth_fraction=1.0,
    )
    at_gate = _plan(
        probability_lcb=0.75,
        asks=[(0.50, 20.0)],
        policy=zero_fee,
        tick_size=0.01,
    )
    assert at_gate is not None
    assert at_gate.expected_edge == pytest.approx(0.25)
    below_reasons: list[str] = []
    assert (
        _plan(
            probability_lcb=0.74,
            asks=[(0.50, 20.0)],
            policy=zero_fee,
            tick_size=0.01,
            rejection_reasons=below_reasons,
        )
        is None
    )
    assert below_reasons == ["edge_below_min"]


def test_plan_rejects_insufficient_depth() -> None:
    assert _plan(asks=[(0.51, 4.0)]) is None


def test_plan_caps_quantity_by_visible_depth_fraction() -> None:
    plan = _plan(
        asks=[(0.50, 1000.0)],
        best_bid=0.49,
        policy=OrderPolicy(
            max_shares=1000.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
        ),
        tick_size=0.01,
    )

    assert plan is not None
    assert plan.intent.quantity == 100.0
    assert plan.visible_depth_total == 1000.0
    assert plan.capacity_at_limit == 1000.0
    assert plan.capacity_policy == 100.0
    assert plan.expected_fill.shares == 100.0


def test_plan_caps_quantity_to_two_tick_depth() -> None:
    plan = _plan(
        asks=[(0.500, 40.0), (0.501, 100.0), (0.502, 50.0)],
        best_bid=0.499,
        policy=OrderPolicy(
            max_shares=1000.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_depth_fraction=1.0,
        ),
        tick_size=0.001,
    )

    assert plan is not None
    assert plan.intent.quantity == 140.0
    assert plan.depth_within_impact == 140.0
    assert plan.capacity_policy == 140.0


def test_plan_rejects_when_two_tick_mid_impact_has_no_depth() -> None:
    plan = _plan(
        asks=[(0.50, 100.0)],
        best_bid=0.40,
        policy=OrderPolicy(
            max_shares=100.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_depth_fraction=1.0,
        ),
        tick_size=0.01,
    )
    assert plan is None


def test_order_policy_validates_capacity_controls() -> None:
    with pytest.raises(ValueError, match="max_depth_fraction"):
        OrderPolicy(
            max_shares=10.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_depth_fraction=0.0,
        )
    with pytest.raises(ValueError, match="max_impact_ticks"):
        OrderPolicy(
            max_shares=10.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_impact_ticks=-1,
        )


def test_client_order_id_is_deterministic_per_config() -> None:
    first = _plan()
    second = _plan()
    other = _plan(config_hash="config-b")
    assert first is not None and second is not None and other is not None
    assert first.intent.client_order_id == second.intent.client_order_id
    assert first.intent.client_order_id != other.intent.client_order_id


def test_plan_rounds_fill_and_intent_to_share_precision() -> None:
    plan = _plan(
        policy=OrderPolicy(
            max_shares=20.009,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
            max_depth_fraction=1.0,
        )
    )
    assert plan is not None
    assert plan.intent.quantity == pytest.approx(20.0)
    assert plan.expected_fill.shares == pytest.approx(20.0)


def test_plan_respects_venue_minimum_order_size() -> None:
    assert _plan(venue_min_order_size=25.0) is None


def test_plan_requires_timezone_aware_creation_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _plan(created_at=datetime(2026, 11, 10, 12, 0))


@pytest.mark.parametrize(
    ("asks", "probability_lcb", "expected_decision"),
    [
        ([(0.52, 20.0), (0.51, 10.0)], 0.597, "BUY"),
        ([(0.52, 20.0)], 0.54, "NO_EDGE"),
        ([(0.531, 20.0)], 0.53, "NO_FILL"),
        ([(0.51, 4.0)], 0.60, "NO_FILL"),
    ],
)
def test_shared_plan_matches_legacy_fill_decisions(
    asks: list[tuple[float, float]],
    probability_lcb: float,
    expected_decision: str,
) -> None:
    """The shadow path's previous inline fill logic must stay decision-equivalent."""
    policy = OrderPolicy(
        max_shares=20.0,
        min_order_size=5.0,
        min_edge=0.05,
        fee_rate=0.05,
        max_depth_fraction=1.0,
        max_impact_ticks=20,
    )
    legacy_limit = min(0.999, probability_lcb)
    legacy_fill = (
        paper_fill_asks(
            asks,
            max_shares=policy.max_shares,
            max_price=legacy_limit,
            fee_rate=policy.fee_rate,
            min_order_size=policy.min_order_size,
        )
        if legacy_limit > 0.0 and probability_lcb > policy.min_edge
        else None
    )
    legacy_edge = (
        None
        if legacy_fill is None
        else probability_lcb - legacy_fill.average_price - legacy_fill.fee_per_share
    )
    legacy_decision = (
        "NO_FILL"
        if legacy_edge is None
        else ("BUY" if legacy_edge >= policy.min_edge else "NO_EDGE")
    )

    plan = _plan(
        asks=asks,
        probability_lcb=probability_lcb,
        policy=policy,
        tick_size=0.001,
    )
    # The plan now owns the edge gate: only a BUY keeps a candidate. A legacy
    # NO_EDGE row had a fill but no order plan any more, so shadow reporting
    # rebuilds it with a zero-edge diagnostic policy.
    assert (plan is not None) == (legacy_decision == "BUY")
    if plan is not None:
        assert legacy_fill is not None
        execution = execute_paper(
            plan,
            asks,
            fee_rate=policy.fee_rate,
            min_order_size=policy.min_order_size,
        )
        assert execution is not None
        assert execution.fill.shares == pytest.approx(legacy_fill.shares)
        assert execution.fill.average_price == pytest.approx(legacy_fill.average_price)
        assert execution.fill.fee == pytest.approx(legacy_fill.fee)
        assert execution.net_edge >= policy.min_edge

    assert legacy_decision == expected_decision


@pytest.mark.parametrize(
    ("probability_lcb", "asks", "expected_reason"),
    [
        (0.0, [(0.01, 20.0)], "limit_nonpositive"),
        (0.04, [(0.01, 20.0)], "max_edge_below_min"),
        (0.54, [(0.52, 20.0)], "edge_below_min"),
        (0.60, [], "no_asks"),
        (0.53, [(0.531, 20.0)], "ask_above_limit"),
        (0.60, [(0.51, 4.0)], "depth_below_min"),
    ],
)
def test_plan_reports_no_fill_reason(
    probability_lcb: float,
    asks: list[tuple[float, float]],
    expected_reason: str,
) -> None:
    reasons: list[str] = []
    plan = _plan(
        probability_lcb=probability_lcb,
        asks=asks,
        tick_size=0.001,
        rejection_reasons=reasons,
    )
    assert plan is None
    assert reasons == [expected_reason]


def test_plan_has_no_rejection_reason_when_executable() -> None:
    reasons: list[str] = []
    plan = _plan(rejection_reasons=reasons)
    assert plan is not None
    assert reasons == []


def test_plan_pricing_is_independent_of_the_edge_gate() -> None:
    """``min_edge`` only decides plan existence, never price or ladder walk.

    The shadow NO_EDGE counterfactual rebuilds a below-gate plan with
    ``min_edge=0``; if the gate influenced the limit or the depth cap, that
    rebuild would fill a different contract than the baseline candidate.
    """
    asks = [(0.52, 20.0), (0.51, 10.0)]

    def policy(min_edge: float) -> OrderPolicy:
        return OrderPolicy(
            max_shares=20.0,
            min_order_size=5.0,
            min_edge=min_edge,
            fee_rate=0.05,
            max_depth_fraction=1.0,
        )

    ungated = _plan(probability_lcb=0.597, asks=asks, policy=policy(0.0))
    gated = _plan(probability_lcb=0.597, asks=asks, policy=policy(0.05))
    assert ungated is not None
    assert gated is not None
    assert gated.intent.limit_price == pytest.approx(0.59)
    assert ungated.intent == gated.intent
    assert ungated.expected_fill == gated.expected_fill
    assert ungated.capacity_policy == gated.capacity_policy
    assert ungated.expected_edge == pytest.approx(gated.expected_edge)

    reasons: list[str] = []
    assert (
        _plan(
            probability_lcb=0.597,
            asks=asks,
            policy=policy(0.5),
            rejection_reasons=reasons,
        )
        is None
    )
    assert reasons == ["edge_below_min"]
