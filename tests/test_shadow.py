from __future__ import annotations

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from polyweather.data.clob import BookLevel, OrderBook
from polyweather.domain.models import Bracket, BracketKind, SettlementStatistic, Unit
from polyweather.domain.predictions import BracketPrediction, PredictionRun
from polyweather.domain.shadow import (
    ShadowDecision,
    ShadowSettlement,
    position_mark_bid,
    settled_won,
    shadow_pnl,
    valid_group_outcomes,
)
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore


def test_shadow_pnl_uses_full_payout_and_costs() -> None:
    assert (
        shadow_pnl(
            shares=50.0,
            notional=3.0,
            fee=0.141,
            won=True,
        )
        == 46.859
    )
    assert (
        shadow_pnl(
            shares=50.0,
            notional=3.0,
            fee=0.141,
            won=False,
        )
        == -3.141
    )


def test_settled_won_flips_the_no_side() -> None:
    """A NO buy wins exactly when its bracket does not settle."""
    assert settled_won(bracket_won=True, side="YES") is True
    assert settled_won(bracket_won=False, side="YES") is False
    assert settled_won(bracket_won=True, side="NO") is False
    assert settled_won(bracket_won=False, side="NO") is True


def test_settled_won_rejects_an_unknown_side() -> None:
    with pytest.raises(ValueError, match="side"):
        settled_won(bracket_won=True, side="SELL")


def test_no_side_pnl_is_the_mirror_position() -> None:
    # 100 NO shares bought at 0.30 with a 1.05 fee pay 100 when the bracket
    # loses and nothing when it wins.
    assert (
        shadow_pnl(
            shares=100.0,
            notional=30.0,
            fee=1.05,
            won=settled_won(bracket_won=False, side="NO"),
        )
        == 68.95
    )
    assert (
        shadow_pnl(
            shares=100.0,
            notional=30.0,
            fee=1.05,
            won=settled_won(bracket_won=True, side="NO"),
        )
        == -31.05
    )


def test_valid_group_outcomes_requires_exactly_one_winner() -> None:
    assert valid_group_outcomes([(1, True), (2, False), (3, False)]) == {
        1: True,
        2: False,
        3: False,
    }
    assert valid_group_outcomes([(1, False), (2, False)]) is None
    assert valid_group_outcomes([(1, True), (2, True)]) is None
    assert valid_group_outcomes([]) is None


# --- NO side persistence and settlement (integration) -------------------------

DSN = os.getenv("TEST_DATABASE_URL")


def _run_and_prediction(*, market_id: str, yes_token: str, model_version: str):
    config = {"logic_version": 6, "selection": "best_net_edge_per_event"}
    run = PredictionRun(
        as_of=datetime(2032, 1, 1, 12, tzinfo=UTC),
        data_cutoff=date(2032, 1, 1),
        target_date=date(2032, 1, 2),
        model="nowcast",
        model_version=model_version,
        lead_days=1,
        min_samples=60,
        confidence=0.95,
        config_hash=payload_hash(config),
        config=config,
    )
    prediction = BracketPrediction(
        station_id="KLAX",
        statistic=SettlementStatistic.HIGHEST,
        event_id=f"event-{market_id}",
        event_slug=f"highest-temperature-in-test-on-january-2-2032-{market_id}",
        market_id=market_id,
        condition_id=None,
        yes_token=yes_token,
        bracket=Bracket(
            label="80°F",
            kind=BracketKind.CLOSED,
            low=Decimal("79.5"),
            high=Decimal("80.5"),
            unit=Unit.F,
            width=Decimal("1"),
        ),
        forecast_f=Decimal("80"),
        probability=0.35,
        probability_lcb=0.30,
        market_price=None,
        market_price_source=None,
        market_price_observed_at=None,
        edge=None,
        edge_lcb=None,
        features_hash=payload_hash({"market_id": market_id}),
    )
    return run, prediction


@pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")
def test_no_decision_persists_its_side_and_marks_from_the_yes_ask() -> None:
    """A NO paper BUY stores side='NO' and marks at 1 - YES best ask."""
    assert DSN is not None
    market_id = f"market-shadow-no-{uuid4().hex[:10]}"
    yes_token = f"yes-shadow-no-{uuid4().hex[:10]}"
    run, prediction = _run_and_prediction(
        market_id=market_id,
        yes_token=yes_token,
        model_version=f"shadow-no-v0-{uuid4().hex[:8]}",
    )
    with PostgresStore(DSN) as store:
        try:
            run_id = store.record_prediction_run(run, [prediction])
            prediction_id = store.conn.execute(
                "SELECT prediction_id FROM bracket_predictions WHERE run_id = %s",
                (run_id,),
            ).fetchone()[0]
            decision = ShadowDecision(
                run_id=run_id,
                prediction_id=int(prediction_id),
                config_hash=run.config_hash,
                config=run.config,
                event_id=prediction.event_id,
                station_id="KLAX",
                statistic="highest",
                market_id=market_id,
                yes_token=yes_token,
                bracket_label="80°F",
                probability=0.65,
                probability_lcb=0.55,
                book_observed_at=datetime(2032, 1, 1, 11, 59, tzinfo=UTC),
                best_ask=0.30,
                fill_shares=100.0,
                fill_average_price=0.30,
                fill_notional=30.0,
                fill_fee=1.05,
                fee_per_share=0.0105,
                net_edge=0.2395,
                decision="BUY",
                side="NO",
            )
            assert store.record_shadow_decisions([decision]) == 1
            decision_id = store.conn.execute(
                "SELECT decision_id FROM shadow_decisions WHERE run_id = %s",
                (run_id,),
            ).fetchone()[0]
            assert store.conn.execute(
                "SELECT side FROM shadow_decisions WHERE decision_id = %s",
                (decision_id,),
            ).fetchone() == ("NO",)

            book = OrderBook(
                token_id=yes_token,
                market="0xshadow-no",
                bids=(BookLevel(price=Decimal("0.66"), size=Decimal("10")),),
                asks=(BookLevel(price=Decimal("0.72"), size=Decimal("10")),),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
                neg_risk=False,
                timestamp="1",
            )
            assert store.record_book(market_id, datetime(2032, 1, 2, 11, tzinfo=UTC), book)

            positions, pnls = store.shadow_portfolio(
                as_of=datetime(2032, 1, 2, 12, tzinfo=UTC),
                run_id=run_id,
            )
            assert pnls == []
            assert len(positions) == 1
            # A NO position exits at the mirror of the YES ask, not at its bid.
            assert positions[0].mark_bid == pytest.approx(0.28)
            assert positions[0].unrealized_pnl == pytest.approx(100.0 * 0.28 - 30.0 - 1.05)

            won = settled_won(bracket_won=False, side="NO")
            settlement = ShadowSettlement(
                decision_id=int(decision_id),
                label_id=777,
                outcome=won,
                pnl=shadow_pnl(
                    shares=100.0,
                    notional=30.0,
                    fee=1.05,
                    won=won,
                ),
                settled_at=datetime(2032, 1, 3, 12, tzinfo=UTC),
            )
            assert store.settle_shadow_decisions([settlement]) == 1
            assert store.conn.execute(
                "SELECT outcome, pnl FROM shadow_decisions WHERE decision_id = %s",
                (decision_id,),
            ).fetchone() == (True, Decimal("68.95"))
        finally:
            store.conn.rollback()


@pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")
def test_decision_without_a_side_defaults_to_yes() -> None:
    """Rows written before migration 0032 keep the YES semantics."""
    assert DSN is not None
    market_id = f"market-shadow-yes-{uuid4().hex[:10]}"
    run, prediction = _run_and_prediction(
        market_id=market_id,
        yes_token=f"yes-shadow-{uuid4().hex[:10]}",
        model_version=f"shadow-yes-v0-{uuid4().hex[:8]}",
    )
    with PostgresStore(DSN) as store:
        try:
            run_id = store.record_prediction_run(run, [prediction])
            prediction_id = store.conn.execute(
                "SELECT prediction_id FROM bracket_predictions WHERE run_id = %s",
                (run_id,),
            ).fetchone()[0]
            decision = ShadowDecision(
                run_id=run_id,
                prediction_id=int(prediction_id),
                config_hash=run.config_hash,
                config=run.config,
                event_id=prediction.event_id,
                station_id="KLAX",
                statistic="highest",
                market_id=market_id,
                yes_token=prediction.yes_token,
                bracket_label="80°F",
                probability=0.5,
                probability_lcb=0.4,
                book_observed_at=datetime(2032, 1, 1, 11, 59, tzinfo=UTC),
                best_ask=0.45,
                fill_shares=50.0,
                fill_average_price=0.06,
                fill_notional=3.0,
                fill_fee=0.141,
                fee_per_share=0.00282,
                net_edge=0.05,
                decision="BUY",
            )
            assert store.record_shadow_decisions([decision]) == 1
            assert store.conn.execute(
                "SELECT side FROM shadow_decisions WHERE run_id = %s",
                (run_id,),
            ).fetchone() == ("YES",)
        finally:
            store.conn.rollback()


def test_position_mark_mirrors_the_yes_ask_for_a_no_position() -> None:
    """A NO exit is the mirror of the YES ask; a missing quote stays missing."""
    assert position_mark_bid(side="YES", best_bid=0.40, best_ask=0.42) == pytest.approx(0.40)
    assert position_mark_bid(side="NO", best_bid=0.40, best_ask=0.42) == pytest.approx(0.58)
    assert position_mark_bid(side="YES", best_bid=None, best_ask=0.42) is None
    assert position_mark_bid(side="NO", best_bid=0.40, best_ask=None) is None
