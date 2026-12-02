from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from polyweather.execution import (
    OrderIntent,
    OrderPlan,
    OrderPolicy,
    OrderSide,
    OrderType,
    SizingPolicy,
    TimeInForce,
)
from polyweather.execution.preflight import preflight_plans
from polyweather.execution.risk import RiskLimits, RiskState
from polyweather.models.drift_source import load_drift_report, validate_drift_age
from polyweather.models.economics import PaperFill


def _plan(
    *,
    event_id: str,
    bracket_label: str,
    expected_edge: float,
    quantity: float = 20.0,
) -> OrderPlan:
    price = 0.5
    intent = OrderIntent(
        client_order_id="pw-original",
        market_id=f"market-{bracket_label}",
        token_id=f"token-{bracket_label}",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        time_in_force=TimeInForce.IOC,
        limit_price=price,
        quantity=quantity,
        created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    )
    return OrderPlan(
        prediction_id=ord(bracket_label[0]),
        event_id=event_id,
        target_date=date(2026, 11, 11),
        station_id="NYC",
        statistic="highest",
        market_id=f"market-{bracket_label}",
        token_id=f"token-{bracket_label}",
        bracket_label=bracket_label,
        probability_lcb=0.60,
        config_hash="config-a",
        min_order_size=5.0,
        intent=intent,
        expected_edge=expected_edge,
        expected_fill=PaperFill(
            shares=quantity,
            notional=quantity * price,
            fee=0.0,
            average_price=price,
            levels=1,
        ),
        visible_depth_total=quantity,
        capacity_at_limit=quantity,
        capacity_policy=quantity,
        depth_within_impact=quantity,
        best_bid=price,
        mid=price,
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


def test_preflight_approves_best_bracket_per_event_only() -> None:
    plans = [
        _plan(event_id="event-a", bracket_label="a1", expected_edge=0.10),
        _plan(event_id="event-a", bracket_label="a2", expected_edge=0.20),
        _plan(event_id="event-b", bracket_label="b1", expected_edge=0.08),
    ]
    result = preflight_plans(plans, _limits())
    assert [item.plan.bracket_label for item in result.approved] == ["a2", "b1"]
    assert [item.plan.bracket_label for item in result.rejected] == ["a1"]
    assert result.rejected[0].decision.reason == "event_already_open"
    assert result.state.open_events == {"event-a", "event-b"}
    assert result.state.total_notional == pytest.approx(20.0)


def test_preflight_resizes_and_rekeys_intent() -> None:
    plan = _plan(event_id="event-a", bracket_label="a1", expected_edge=0.10)
    result = preflight_plans([plan], _limits(max_order_notional=5.0))
    assert len(result.approved) == 1
    item = result.approved[0]
    assert item.decision.reason == "approved_resized"
    assert item.intent is not None
    assert item.intent.quantity == pytest.approx(10.0)
    assert item.intent.client_order_id != plan.intent.client_order_id
    assert result.state.total_notional == pytest.approx(5.0)


def test_preflight_rejects_when_existing_event_is_open() -> None:
    state = RiskState(open_events=frozenset({"event-a"}))
    result = preflight_plans(
        [_plan(event_id="event-a", bracket_label="a1", expected_edge=0.10)],
        _limits(),
        state=state,
    )
    assert result.approved == ()
    assert result.rejected[0].decision.reason == "event_already_open"
    assert result.state is state


def test_sizing_for_drift_halves_fixed_cap_but_not_kelly_probe() -> None:
    from scripts.preflight_orders import _sizing_for_drift

    policy = OrderPolicy(max_shares=100.0, min_order_size=5.0, min_edge=0.05, fee_rate=0.0)
    fixed_policy, fixed_sizing = _sizing_for_drift(policy, None, 0.5)
    assert fixed_sizing is None
    assert fixed_policy.max_shares == pytest.approx(50.0)

    kelly = SizingPolicy(bankroll=1000.0, fraction=0.25, multiplier=0.8, max_shares=100.0)
    kelly_policy, kelly_sizing = _sizing_for_drift(policy, kelly, 0.5)
    assert kelly_policy is policy
    assert kelly_sizing is not None
    assert kelly_sizing.multiplier == pytest.approx(0.4)
    assert kelly_sizing.max_shares == pytest.approx(100.0)


def test_load_drift_index_rejects_filtered_report(tmp_path) -> None:
    path = tmp_path / "filtered.json"
    path.write_text(
        json.dumps({"complete": False, "scopes": []}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="filtered/incomplete"):
        load_drift_report(path)


def test_load_drift_index_accepts_complete_report(tmp_path) -> None:
    path = tmp_path / "complete.json"
    path.write_text(
        json.dumps(
            {
                "complete": True,
                "start": "2026-08-01",
                "end": "2026-11-09",
                "scopes": [
                    {
                        "station_id": "NYC",
                        "model": "gfs_seamless",
                        "lead_days": 1,
                        "statistic": "highest",
                        "risk_multiplier": 1.0,
                        "status": "ok",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    report = load_drift_report(path)
    assert len(report.report_hash) == 64
    assert report.start == date(2026, 8, 1)
    assert report.end == date(2026, 11, 9)
    assert report.index.multiplier(
        station_id="NYC",
        model="gfs_seamless",
        statistic="highest",
        lead_days=1,
    ) == (1.0, "drift_ok")


def test_drift_report_pit_and_freshness_guards() -> None:
    as_of = date(2026, 11, 10)
    validate_drift_age(report_end=date(2026, 11, 9), as_of=as_of, max_age_days=3)
    with pytest.raises(ValueError, match="not before run as_of"):
        validate_drift_age(
            report_end=date(2026, 11, 11),
            as_of=as_of,
            max_age_days=3,
        )
    with pytest.raises(ValueError, match="not before run as_of"):
        validate_drift_age(
            report_end=date(2026, 11, 10),
            as_of=as_of,
            max_age_days=3,
        )
    with pytest.raises(ValueError, match="stale"):
        validate_drift_age(
            report_end=date(2026, 11, 1),
            as_of=as_of,
            max_age_days=3,
        )


def test_load_drift_index_requires_dates(tmp_path) -> None:
    path = tmp_path / "no-dates.json"
    path.write_text(
        json.dumps({"complete": True, "scopes": []}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="valid start/end dates"):
        load_drift_report(path)


# --- row sizing (R3-probe-edge-gate-blocks-resize, R3-preflight-sizing-wiring) --


def _row_planner(
    *,
    probability_lcb: float,
    asks: list[tuple[float, float]],
):
    from polyweather.execution import plan_buy_order

    def build(
        *,
        policy: OrderPolicy,
        rejection_reasons: list[str] | None = None,
    ) -> OrderPlan | None:
        return plan_buy_order(
            prediction_id=1,
            event_id="event-a",
            target_date=date(2026, 11, 11),
            station_id="NYC",
            statistic="highest",
            market_id="market-a",
            token_id="token-a",
            bracket_label="a1",
            probability_lcb=probability_lcb,
            venue_min_order_size=5.0,
            asks=asks,
            policy=policy,
            tick_size=0.01,
            config_hash="config-a",
            created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
            rejection_reasons=[] if rejection_reasons is None else rejection_reasons,
        )

    return build


def _row_policy(*, min_edge: float = 0.05, fee_rate: float = 0.0) -> OrderPolicy:
    return OrderPolicy(
        max_shares=1100.0,
        min_order_size=5.0,
        min_edge=min_edge,
        fee_rate=fee_rate,
        max_depth_fraction=1.0,
        max_impact_ticks=100,
    )


def test_replan_at_builds_the_plan_for_a_candidate_size() -> None:
    from scripts.preflight_orders import _replan_at

    planner = _replan_at(
        _row_planner(probability_lcb=0.50, asks=[(0.40, 1000.0)]),
        _row_policy(),
    )
    plan = planner(20.0)
    assert plan is not None
    assert plan.intent.quantity == pytest.approx(20.0)
    assert plan.intent.limit_price == pytest.approx(0.50)
    assert plan.intent.client_order_id.startswith("pw-")

    too_small = planner(1.0)
    assert too_small is None


def test_sized_plan_uses_the_point_probability_for_the_wager() -> None:
    """Kelly uses p; the plan gate still uses p_lcb."""
    from scripts.preflight_orders import _sized_plan

    planner = _row_planner(probability_lcb=0.55, asks=[(0.40, 1000.0)])
    sizing = SizingPolicy(bankroll=1000.0, fraction=0.25)

    plan, reason = _sized_plan(planner, policy=_row_policy(), sizing=sizing, probability=0.60)
    assert reason == ""
    assert plan is not None
    # f* = (0.60 - 0.40) / 0.60 = 1/3, wager = 1000*0.25/3, shares = wager / 0.40.
    assert plan.intent.quantity == pytest.approx(208.33)

    bound_plan, _ = _sized_plan(planner, policy=_row_policy(), sizing=sizing, probability=0.55)
    assert bound_plan is not None
    assert bound_plan.intent.quantity == pytest.approx(156.25)


def test_sized_plan_probes_without_the_gate_and_gates_the_final_size() -> None:
    """A deep ladder can clear min_edge only at the Kelly size, not at max size."""
    from scripts.preflight_orders import _sized_plan

    # 100 shares at 0.50, then 1000 at 0.58: the max-size fill averages 0.573,
    # so its conservative edge (0.027) is below min_edge while the resized fill
    # pays 0.52 and clears it.
    planner = _row_planner(probability_lcb=0.60, asks=[(0.50, 100.0), (0.58, 1000.0)])
    plan, reason = _sized_plan(
        planner,
        policy=_row_policy(min_edge=0.05),
        sizing=SizingPolicy(bankroll=1000.0, fraction=0.25),
        probability=0.65,
    )

    # The probe at maximum size is below the gate, so gating it first would
    # drop the row before Kelly shrinks it.
    assert planner(
        policy=_row_policy(min_edge=0.05),
        rejection_reasons=[],
    ) is None
    assert reason == ""
    assert plan is not None
    assert plan.expected_edge >= 0.05
    assert plan.intent.quantity < 1100.0


def test_sized_plan_reports_the_gate_when_the_final_size_still_fails() -> None:
    from scripts.preflight_orders import _sized_plan

    plan, reason = _sized_plan(
        _row_planner(probability_lcb=0.42, asks=[(0.40, 1000.0)]),
        policy=_row_policy(min_edge=0.05, fee_rate=0.05),
        sizing=SizingPolicy(bankroll=1000.0, fraction=0.25),
        probability=0.60,
    )

    assert plan is None
    assert reason == "edge_below_min"


def test_sized_plan_fixed_sizing_keeps_the_gate() -> None:
    from scripts.preflight_orders import _sized_plan

    plan, reason = _sized_plan(
        _row_planner(probability_lcb=0.42, asks=[(0.40, 1000.0)]),
        policy=_row_policy(min_edge=0.05, fee_rate=0.05),
        sizing=None,
        probability=0.60,
    )

    assert plan is None
    assert reason == "edge_below_min"


@pytest.mark.parametrize("probability", [None, -0.1, 1.5, float("nan")])
def test_sized_plan_skips_an_unusable_probability(probability: float | None) -> None:
    from scripts.preflight_orders import _sized_plan

    plan, reason = _sized_plan(
        _row_planner(probability_lcb=0.55, asks=[(0.40, 1000.0)]),
        policy=_row_policy(),
        sizing=SizingPolicy(bankroll=1000.0, fraction=0.25),
        probability=probability,
    )

    assert plan is None
    assert reason == "invalid_probability"
