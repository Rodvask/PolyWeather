from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from scripts.shadow_fills import (
    _book_rejection_reason,
    _is_late_decision,
    _select_event_winners,
    _suppress_prior_buys,
)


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
