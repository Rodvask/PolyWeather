from __future__ import annotations

import math
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest

from polyweather.engine.skill import MIN_EVENTS, Skill, market_probability, sample_slot
from polyweather.engine.store import EngineStore
from polyweather.storage.postgres import apply_migrations

DSN = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")
NOW = datetime(2031, 3, 10, 18, 0, tzinfo=UTC)


def test_market_probability_uses_the_yes_mid_then_the_no_book() -> None:
    assert market_probability(0.40, 0.44, 0.50, 0.60) == pytest.approx(0.42)
    assert market_probability(None, 0.44, 0.80, 0.84) == pytest.approx(0.18)
    # One-sided books on both tokens carry no mid.
    assert market_probability(0.40, None, 0.80, None) is None


def test_market_probability_skips_wide_spreads() -> None:
    assert market_probability(0.40, 0.44, None, None, max_spread=0.10) == pytest.approx(0.42)
    # A wide YES book falls back to the NO mid; both wide is unknown.
    assert market_probability(0.10, 0.60, 0.70, 0.74, max_spread=0.10) == pytest.approx(0.28)
    assert market_probability(0.10, 0.60, 0.20, 0.90, max_spread=0.10) is None
    assert market_probability(0.10, 0.60, None, None) == pytest.approx(0.35)


def test_sample_slot_floors_to_half_hours() -> None:
    assert sample_slot(datetime(2031, 3, 10, 18, 29, 59, tzinfo=UTC)) == datetime(
        2031, 3, 10, 18, 0, tzinfo=UTC
    )
    assert sample_slot(datetime(2031, 3, 10, 18, 30, 1, tzinfo=UTC)) == datetime(
        2031, 3, 10, 18, 30, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("n", "events", "model", "market", "min_n", "allowed"),
    [
        (500, MIN_EVENTS, 0.20, 0.25, 200, True),
        (500, MIN_EVENTS, 0.25, 0.20, 200, False),  # the market forecasts better
        (199, MIN_EVENTS, 0.10, 0.25, 200, False),  # too few predictions
        (500, MIN_EVENTS - 1, 0.10, 0.25, 200, False),  # too few independent days
        (0, 0, None, None, 200, False),  # nothing measured yet
        (0, 0, None, None, 0, True),  # gate disabled
    ],
)
def test_entries_need_proven_skill(
    n: int, events: int, model: float | None, market: float | None, min_n: int, allowed: bool
) -> None:
    skill = Skill(n=n, events=events, model_loss=model, market_loss=market, min_n=min_n)
    assert skill.allows_entries is allowed


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    assert DSN is not None
    with psycopg.connect(DSN) as connection:
        apply_migrations(connection)
        connection.execute("DELETE FROM engine_predictions")
        try:
            yield connection
        finally:
            connection.rollback()


def _row(market: str, slot: datetime, p: float, market_p: float, *, tradable: bool = True):
    return {
        "market_id": market,
        "slot": slot,
        "event_id": f"evt-{market}",
        "target_date": date(2031, 3, 10),
        "p": p,
        "market_p": market_p,
        "tradable": tradable,
        "p_lcb": p,
        "p_ucb": p,
        "analog_p": p,
        "forecast_p": None,
    }


@needs_db
def test_skill_scores_resolved_tradable_predictions(conn: psycopg.Connection[Any]) -> None:
    store = EngineStore(conn)
    slot = NOW - timedelta(hours=2)
    store.record_predictions(
        [
            _row("a", slot, 0.9, 0.6),
            _row("b", slot, 0.0, 0.3),  # model certain and wrong: clipped, not infinite
            _row("c", slot, 0.5, 0.5, tradable=False),
            _row("d", NOW - timedelta(days=30), 0.9, 0.6),  # outside the window
            _row("e", slot, 0.9, 0.6),  # never resolved
        ]
    )
    # The same slot again (the next cycle in it) keeps the first reading.
    store.record_predictions([_row("a", slot, 0.1, 0.1)])
    store.resolve_predictions({"a": True, "b": True, "c": False, "d": True})

    skill = store.skill(NOW - timedelta(days=14), min_n=1)
    assert (skill.n, skill.events) == (2, 2)
    assert skill.model_loss == pytest.approx((-math.log(0.9) - math.log(0.005)) / 2)
    assert skill.market_loss == pytest.approx((-math.log(0.6) - math.log(0.3)) / 2)
    assert skill.allows_entries is False

    store.prune_predictions(NOW - timedelta(days=14))
    assert conn.execute("SELECT count(*) FROM engine_predictions").fetchone() == (4,)


@needs_db
def test_unresolved_events_lists_events_still_waiting(conn: psycopg.Connection[Any]) -> None:
    store = EngineStore(conn)
    slot = NOW - timedelta(hours=2)
    old = dict(_row("old", slot, 0.5, 0.5), target_date=date(2031, 2, 1))
    store.record_predictions([_row("a", slot, 0.9, 0.6), _row("b", slot, 0.9, 0.6), old])
    store.resolve_predictions({"a": True})
    assert store.unresolved_events(date(2031, 3, 1)) == ["evt-b"]


@needs_db
def test_predictions_keep_the_asks(conn: psycopg.Connection[Any]) -> None:
    store = EngineStore(conn)
    slot = NOW - timedelta(hours=2)
    store.record_predictions([dict(_row("a", slot, 0.9, 0.6), yes_ask=0.62, no_ask=0.41)])
    assert conn.execute(
        "SELECT yes_ask, no_ask FROM engine_predictions WHERE market_id = 'a'"
    ).fetchone() == (0.62, 0.41)


@needs_db
def test_predictions_keep_the_bounds_and_components(conn: psycopg.Connection[Any]) -> None:
    store = EngineStore(conn)
    slot = NOW - timedelta(hours=2)
    blended = dict(
        _row("a", slot, 0.9, 0.6), p_lcb=0.85, p_ucb=0.94, analog_p=0.88, forecast_p=0.95
    )
    store.record_predictions([blended, _row("b", slot, 0.7, 0.6)])
    rows = conn.execute(
        "SELECT p_lcb, p_ucb, analog_p, forecast_p FROM engine_predictions ORDER BY market_id"
    ).fetchall()
    assert rows == [(0.85, 0.94, 0.88, 0.95), (0.7, 0.7, 0.7, None)]


@needs_db
def test_consensus_bought_events_lists_only_filled_consensus_buys(
    conn: psycopg.Connection[Any],
) -> None:
    conn.execute("DELETE FROM engine_orders WHERE mode = 'paper'")
    for event_id, reason, filled in [
        ("e-filled", "consensus: p=0.97 market=0.91 avg=0.90", 5),
        ("e-unfilled", "consensus: p=0.97 market=0.91 avg=0.90", 0),
        ("e-edge", "p=0.9 p_lcb=0.88", 5),
        ("e-sell", "take_profit: bid=0.99", 5),
    ]:
        conn.execute(
            """
            INSERT INTO engine_orders (mode, created_at, event_id, event_slug, station_id,
                city, target_date, market_id, bracket_label, token_id, side, action, reason,
                prob, prob_lcb, limit_price, requested_shares, filled_shares, status)
            VALUES ('paper', %s, %s, 's', 'st', 'c', '2031-03-10', 'm', 'l', %s, 'NO',
                    %s, %s, 0.97, 0.95, 0.9, 5, %s, 'filled')
            """,
            (NOW, event_id, event_id, "BUY" if reason.startswith("consensus:") else "SELL",
             reason, filled),
        )
    store = EngineStore(conn)
    assert store.consensus_bought_events("paper") == {"e-filled"}


@needs_db
def test_consensus_results_lists_finished_consensus_positions(
    conn: psycopg.Connection[Any],
) -> None:
    conn.execute("DELETE FROM engine_orders WHERE mode = 'paper'")
    conn.execute("DELETE FROM engine_positions WHERE mode = 'paper'")
    for token, status, pnl, closed_h, reason in [
        ("t1", "settled", -4.5, 3, "consensus: p=0.97"),
        ("t2", "settled", 0.6, 1, "consensus: p=0.96"),
        ("t3", "settled", 2.0, 2, "p=0.9 p_lcb=0.88"),  # an edge entry
        ("t4", "open", 0.0, None, "consensus: p=0.98"),
    ]:
        conn.execute(
            """
            INSERT INTO engine_positions (mode, token_id, event_id, event_slug, station_id,
                city, target_date, market_id, bracket_label, side, shares, cost,
                realized_pnl, status, opened_at, updated_at, closed_at)
            VALUES ('paper', %s, 'e', 's', 'st', 'c', '2031-03-10', 'm', 'l', 'NO', 5, 0,
                    %s, %s, %s, %s, %s)
            """,
            (token, pnl, status, NOW - timedelta(hours=5), NOW,
             None if closed_h is None else NOW - timedelta(hours=closed_h)),
        )
        conn.execute(
            """
            INSERT INTO engine_orders (mode, created_at, event_id, event_slug, station_id,
                city, target_date, market_id, bracket_label, token_id, side, action, reason,
                prob, prob_lcb, limit_price, requested_shares, filled_shares, status)
            VALUES ('paper', %s, 'e', 's', 'st', 'c', '2031-03-10', 'm', 'l', %s, 'NO',
                    'BUY', %s, 0.97, 0.95, 0.9, 5, 5, 'filled')
            """,
            (NOW - timedelta(hours=5), token, reason),
        )
    store = EngineStore(conn)
    assert store.consensus_results("paper") == [0.6, -4.5]
    assert store.consensus_results("paper", since=NOW - timedelta(hours=2)) == [0.6]
