from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from polyweather.execution import OrderPolicy, plan_buy_order
from polyweather.models.drift import DriftMultiplierIndex
from polyweather.models.drift_source import DriftReport
from polyweather.models.economics import PaperFill
from scripts.shadow_fills import (
    SideCandidate,
    _all_rows_missing_drift_scope,
    _book_rejection_reason,
    _drift_multiplier,
    _is_late_decision,
    _no_side_pricing,
    _plan_with_diagnostics,
    _policy_for_drift,
    _preferred_side,
    _select_event_winners,
    _side_candidate,
    _suppress_prior_buys,
)


def _make_plan(probability_lcb: float, asks: list[tuple[float, float]]):
    def build(*, policy: OrderPolicy, rejection_reasons: list[str]):
        return plan_buy_order(
            prediction_id=1,
            event_id="event-1",
            target_date=date(2026, 11, 11),
            station_id="polymarket_global:KLAX",
            statistic="highest",
            market_id="market-1",
            token_id="token-yes",
            bracket_label="70-71",
            probability_lcb=probability_lcb,
            venue_min_order_size=5.0,
            asks=asks,
            policy=policy,
            tick_size=0.01,
            config_hash="config-a",
            created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
            rejection_reasons=rejection_reasons,
        )

    return build


def _policy(min_edge: float = 0.05) -> OrderPolicy:
    return OrderPolicy(
        max_shares=100.0,
        min_order_size=5.0,
        min_edge=min_edge,
        fee_rate=0.05,
        max_depth_fraction=1.0,
    )


def test_plan_with_diagnostics_keeps_the_below_gate_fill() -> None:
    """The order plan enforces min_edge; the NO_EDGE report still needs a fill."""
    plan, reasons = _plan_with_diagnostics(
        _make_plan(0.54, [(0.52, 20.0)]),
        _policy(),
    )

    assert reasons == []
    assert plan is not None
    assert plan.expected_edge < 0.05


def test_plan_with_diagnostics_reports_other_rejections() -> None:
    plan, reasons = _plan_with_diagnostics(
        _make_plan(0.60, [(0.61, 20.0)]),
        _policy(),
    )

    assert plan is None
    assert reasons == ["ask_above_limit"]


def test_plan_with_diagnostics_keeps_an_above_gate_plan_unchanged() -> None:
    plan, reasons = _plan_with_diagnostics(
        _make_plan(0.597, [(0.52, 20.0), (0.51, 10.0)]),
        _policy(),
    )

    assert reasons == []
    assert plan is not None
    assert plan.expected_edge >= 0.05


def test_select_event_winners_keeps_best_buy_per_event() -> None:
    decisions: list[dict[str, object]] = [
        {"event_key": "event-a", "net_edge": 0.08, "decision": "BUY"},
        {"event_key": "event-a", "net_edge": 0.12, "decision": "BUY"},
        {"event_key": "event-a", "net_edge": 0.30, "decision": "NO_EDGE"},
        {"event_key": "event-b", "net_edge": 0.06, "decision": "BUY"},
    ]

    assert _select_event_winners(decisions) == 2
    assert [record["decision"] for record in decisions] == [
        "DUPLICATE_EVENT",
        "BUY",
        "NO_EDGE",
        "BUY",
    ]


def test_book_rejection_rejects_one_sided_and_non_accepting_books() -> None:
    assert (
        _book_rejection_reason(
            best_bid=None,
            best_bid_size=0.0,
            best_ask=0.001,
            best_ask_size=100.0,
            accepting_orders=True,
            closed=False,
        )
        == "one_sided_book"
    )
    assert (
        _book_rejection_reason(
            best_bid=0.98,
            best_bid_size=0.0,
            best_ask=0.99,
            best_ask_size=100.0,
            accepting_orders=True,
            closed=False,
        )
        == "one_sided_book"
    )
    assert (
        _book_rejection_reason(
            best_bid=0.98,
            best_bid_size=100.0,
            best_ask=0.99,
            best_ask_size=100.0,
            accepting_orders=False,
            closed=False,
        )
        == "market_not_accepting"
    )
    assert (
        _book_rejection_reason(
            best_bid=0.99,
            best_bid_size=100.0,
            best_ask=0.98,
            best_ask_size=100.0,
            accepting_orders=True,
            closed=False,
        )
        == "crossed_book"
    )


def test_book_rejection_accepts_two_sided_uncrossed_book() -> None:
    assert (
        _book_rejection_reason(
            best_bid=0.98,
            best_bid_size=100.0,
            best_ask=0.99,
            best_ask_size=100.0,
            accepting_orders=True,
            closed=False,
        )
        is None
    )
    assert (
        _book_rejection_reason(
            best_bid=0.80,
            best_bid_size=100.0,
            best_ask=0.99,
            best_ask_size=100.0,
            accepting_orders=True,
            closed=False,
            max_spread_cents=10.0,
        )
        == "wide_spread"
    )


def test_select_event_winners_ignores_events_without_buy() -> None:
    decisions: list[dict[str, object]] = [
        {"event_key": "event-a", "net_edge": 0.01, "decision": "NO_EDGE"},
        {"event_key": "event-a", "net_edge": 0.02, "decision": "NO_EDGE"},
    ]

    assert _select_event_winners(decisions) == 0
    assert all(record["decision"] == "NO_EDGE" for record in decisions)


def test_suppress_prior_buys_blocks_only_already_held_events() -> None:
    decisions: list[dict[str, object]] = [
        {"event_key": "held", "decision": "BUY"},
        {"event_key": "new", "decision": "BUY"},
        {"event_key": "held", "decision": "NO_EDGE"},
    ]

    assert _suppress_prior_buys(decisions, {"held"}) == 1
    assert [record["decision"] for record in decisions] == [
        "DUPLICATE_EVENT",
        "BUY",
        "NO_EDGE",
    ]


def test_late_decision_rejects_only_after_station_cutoff() -> None:
    # KLAX on 2026-11-11 is PST (UTC-8): 15:00 + 15 min grace = 23:15 UTC.
    cutoff = datetime(2026, 11, 11, 23, 15, tzinfo=UTC)
    assert not _is_late_decision(
        as_of=cutoff,
        target_date=date(2026, 11, 11),
        station_id="polymarket_global:KLAX",
    )
    assert _is_late_decision(
        as_of=cutoff + timedelta(seconds=1),
        target_date=date(2026, 11, 11),
        station_id="polymarket_global:KLAX",
    )


def test_late_decision_uses_each_station_timezone() -> None:
    # KHOU is CST (UTC-6): its cutoff is 21:15 UTC, earlier than KLAX.
    as_of = datetime(2026, 11, 11, 21, 16, tzinfo=UTC)
    assert _is_late_decision(
        as_of=as_of,
        target_date=date(2026, 11, 11),
        station_id="polymarket_global:KHOU",
    )
    assert not _is_late_decision(
        as_of=as_of,
        target_date=date(2026, 11, 11),
        station_id="polymarket_global:KLAX",
    )


def _drift_report(*scopes: dict[str, object]) -> DriftReport:
    return DriftReport(
        index=DriftMultiplierIndex(scopes),
        report_hash="a" * 64,
        start=date(2026, 11, 1),
        end=date(2026, 11, 9),
    )


def test_drift_multiplier_is_scope_local_and_fails_closed() -> None:
    report = _drift_report(
        {
            "station_id": "KLAX",
            "model": "nowcast@15",
            "lead_days": 1,
            "statistic": "highest",
            "risk_multiplier": 0.5,
            "status": "warning",
        }
    )
    assert _drift_multiplier(
        None,
        station_id="KLAX",
        model="nowcast@15",
        statistic="highest",
        lead_days=1,
    ) == (1.0, None)
    assert _drift_multiplier(
        report,
        station_id="KLAX",
        model="nowcast@15",
        statistic="highest",
        lead_days=1,
    ) == (0.5, "drift_warning")
    assert _drift_multiplier(
        report,
        station_id="KLAX",
        model="nowcast@15",
        statistic="highest",
        lead_days=2,
    ) == (0.0, "drift_scope_missing")


def test_drift_policy_scales_only_the_share_cap() -> None:
    policy = OrderPolicy(
        max_shares=100.0,
        min_order_size=5.0,
        min_edge=0.05,
        fee_rate=0.05,
    )
    assert _policy_for_drift(policy, 1.0) is policy
    reduced = _policy_for_drift(policy, 0.5)
    assert reduced.max_shares == 50.0
    assert reduced.min_order_size == 5.0
    assert reduced.max_depth_fraction == policy.max_depth_fraction


def test_all_rows_missing_drift_scope_is_an_error() -> None:
    assert _all_rows_missing_drift_scope(
        drift_candidates=3,
        drift_paused=3,
        decisions=0,
        paused_by_reason={"drift_scope_missing": 3},
    )
    assert not _all_rows_missing_drift_scope(
        drift_candidates=3,
        drift_paused=2,
        decisions=0,
        paused_by_reason={"drift_scope_missing": 2},
    )
    assert not _all_rows_missing_drift_scope(
        drift_candidates=3,
        drift_paused=3,
        decisions=1,
        paused_by_reason={"drift_scope_missing": 3},
    )
    assert not _all_rows_missing_drift_scope(
        drift_candidates=3,
        drift_paused=3,
        decisions=0,
        paused_by_reason={"drift_drift": 3},
    )


# --- NO side -----------------------------------------------------------------


def test_no_side_pricing_mirrors_the_yes_bid_ladder() -> None:
    """NO is priced as the complement of the YES bid, as relative_value does."""
    pricing, reason = _no_side_pricing(
        probability=0.35,
        probability_ucb=0.45,
        bids=[(0.70, 30.0), (0.66, 10.0)],
    )

    assert reason == ""
    assert pricing is not None
    assert pricing.asks == [(0.30, 30.0), (0.34, 10.0)]
    assert pricing.probability == pytest.approx(0.65)
    assert pricing.probability_lcb == pytest.approx(0.55)


def test_no_side_pricing_reports_no_book_without_a_usable_bid() -> None:
    pricing, reason = _no_side_pricing(
        probability=0.35,
        probability_ucb=0.45,
        bids=[],
    )

    assert pricing is None
    assert reason == "NO_BOOK"


def test_no_side_pricing_reports_a_missing_upper_bound() -> None:
    pricing, reason = _no_side_pricing(
        probability=0.35,
        probability_ucb=None,
        bids=[(0.70, 30.0)],
    )

    assert pricing is None
    assert reason == "missing_ucb"


def test_side_candidate_gates_the_no_side_on_the_upper_bound() -> None:
    pricing, _ = _no_side_pricing(
        probability=0.35,
        probability_ucb=0.45,
        bids=[(0.70, 30.0)],
    )
    assert pricing is not None
    candidate, reason = _side_candidate(
        side="NO",
        probability=pricing.probability,
        probability_lcb=pricing.probability_lcb,
        asks=pricing.asks,
        ask_source=pricing.ask_source,
        make_plan=_make_plan(pricing.probability_lcb, pricing.asks),
        policy=_policy(),
        fee_rate=0.05,
        min_order_size=5.0,
    )

    assert reason == ""
    assert candidate is not None
    assert candidate.side == "NO"
    assert candidate.decision == "BUY"
    assert candidate.fill.average_price == pytest.approx(0.30)
    # (1 - p_ucb) - no_ask - fee(no_ask)
    assert candidate.net_edge == pytest.approx(0.55 - 0.30 - 0.0105)
    assert candidate.best_ask == pytest.approx(0.30)
    assert candidate.ask_depth == pytest.approx(30.0)
    assert candidate.ask_source == "yes_bid_complement"


def test_side_candidate_keeps_a_below_gate_no_fill() -> None:
    """A NO side below the gate is still reported as a NO_EDGE counterfactual."""
    pricing, _ = _no_side_pricing(
        probability=0.35,
        probability_ucb=0.60,
        bids=[(0.64, 30.0)],
    )
    assert pricing is not None
    candidate, reason = _side_candidate(
        side="NO",
        probability=pricing.probability,
        probability_lcb=pricing.probability_lcb,
        asks=pricing.asks,
        ask_source=pricing.ask_source,
        make_plan=_make_plan(pricing.probability_lcb, pricing.asks),
        policy=_policy(),
        fee_rate=0.05,
        min_order_size=5.0,
    )

    assert reason == ""
    assert candidate is not None
    assert candidate.decision == "NO_EDGE"
    assert candidate.net_edge == pytest.approx(0.40 - 0.36 - 0.05 * 0.36 * 0.64)
    assert candidate.net_edge < 0.05


def test_side_candidate_reports_the_plan_rejection() -> None:
    candidate, reason = _side_candidate(
        side="YES",
        probability=0.6,
        probability_lcb=0.6,
        asks=[(0.61, 20.0)],
        ask_source="book",
        make_plan=_make_plan(0.6, [(0.61, 20.0)]),
        policy=_policy(),
        fee_rate=0.05,
        min_order_size=5.0,
    )

    assert candidate is None
    assert reason == "ask_above_limit"


def test_side_candidate_requires_a_price_source() -> None:
    candidate, reason = _side_candidate(
        side="NO",
        probability=0.6,
        probability_lcb=0.5,
        asks=None,
        ask_source="yes_bid_complement",
        make_plan=_make_plan(0.5, []),
        policy=_policy(),
        fee_rate=0.05,
        min_order_size=5.0,
    )

    assert candidate is None
    assert reason == "side_unavailable"


def test_preferred_side_takes_the_higher_net_edge_after_fees() -> None:
    yes = _candidate(side="YES", net_edge=0.02)
    no = _candidate(side="NO", net_edge=0.09)

    assert _preferred_side([yes, no]) is no
    assert _preferred_side([no, yes]) is no
    assert _preferred_side([]) is None


def test_select_event_winners_keeps_one_buy_side_per_event() -> None:
    """Worst-case event exposure stays one trade even with two sides."""
    decisions: list[dict[str, object]] = [
        {"event_key": "event-a", "net_edge": 0.04, "decision": "BUY", "side": "YES"},
        {"event_key": "event-a", "net_edge": 0.11, "decision": "BUY", "side": "NO"},
        {"event_key": "event-b", "net_edge": 0.03, "decision": "NO_EDGE", "side": "NO"},
    ]

    assert _select_event_winners(decisions) == 1
    assert [record["decision"] for record in decisions] == [
        "DUPLICATE_EVENT",
        "BUY",
        "NO_EDGE",
    ]


def _candidate(*, side: str, net_edge: float) -> SideCandidate:
    return SideCandidate(
        side=side,
        probability=0.5,
        probability_lcb=0.5,
        ask_source="book",
        best_ask=0.5,
        ask_depth=10.0,
        fill=PaperFill(
            shares=10.0,
            notional=5.0,
            fee=0.0,
            average_price=0.5,
            levels=1,
        ),
        net_edge=net_edge,
        decision="BUY",
    )


def test_diagnostic_rebuild_matches_the_ungated_plan() -> None:
    """The rebuild with min_edge=0 must not walk a different ladder or limit."""
    asks = [(0.52, 20.0), (0.51, 10.0)]
    plan, reasons = _plan_with_diagnostics(_make_plan(0.54, asks), _policy())
    ungated = _make_plan(0.54, asks)(
        policy=_policy(min_edge=0.0),
        rejection_reasons=[],
    )

    assert reasons == []
    assert plan is not None
    assert ungated is not None
    assert plan.intent.limit_price == ungated.intent.limit_price
    assert plan.intent == ungated.intent
    assert plan.expected_fill == ungated.expected_fill
    assert plan.expected_edge == pytest.approx(ungated.expected_edge)
