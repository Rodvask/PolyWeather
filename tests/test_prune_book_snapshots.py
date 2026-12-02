"""Integration tests for REST book retention.

A book row is only deleted when nothing can still read it: not the newest row of
its token (``latest_book`` without a cutoff), not a book a prediction priced
from, and not a book a paper/shadow decision filled against.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from polyweather.data.clob import BookLevel, OrderBook
from polyweather.domain.models import Bracket, BracketKind, SettlementStatistic, Unit
from polyweather.domain.predictions import BracketPrediction, PredictionRun
from polyweather.domain.shadow import ShadowDecision
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore
from polyweather.storage.retention import get_spec, prune

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _book(token_id: str, market_id: str) -> OrderBook:
    return OrderBook(
        token_id=token_id,
        market=market_id,
        bids=(BookLevel(price=Decimal("0.40"), size=Decimal("10")),),
        asks=(BookLevel(price=Decimal("0.42"), size=Decimal("10")),),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
        neg_risk=False,
        timestamp="1",
    )


def _prediction(
    market_id: str,
    token_id: str,
    *,
    book_at: datetime | None,
) -> BracketPrediction:
    return BracketPrediction(
        station_id="KLAX",
        statistic=SettlementStatistic.HIGHEST,
        event_id="event-book-retention",
        event_slug="book-retention",
        market_id=market_id,
        condition_id=None,
        yes_token=token_id,
        bracket=Bracket(
            label="80°F",
            kind=BracketKind.CLOSED,
            low=Decimal("79.5"),
            high=Decimal("80.5"),
            unit=Unit.F,
            width=Decimal("1"),
        ),
        forecast_f=Decimal("80"),
        probability=0.5,
        probability_lcb=0.4,
        market_price=Decimal("0.42") if book_at else None,
        market_price_source="book" if book_at else None,
        market_price_observed_at=book_at,
        edge=Decimal("0.05") if book_at else None,
        edge_lcb=Decimal("-0.05") if book_at else None,
        features_hash=payload_hash({"market_id": market_id}),
    )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_book_prune_keeps_referenced_and_newest_rows() -> None:
    assert TEST_DSN is not None
    suffix = uuid4().hex[:8]
    market_a = f"book-market-a-{suffix}"
    market_b = f"book-market-b-{suffix}"
    market_c = f"book-market-c-{suffix}"
    token_a = f"yes-{market_a}"
    token_b = f"yes-{market_b}"
    token_c = f"yes-{market_c}"

    now = datetime.now(UTC)
    referenced_at = now - timedelta(days=62)
    shadow_at = now - timedelta(days=58)
    plain_old_at = now - timedelta(days=55)
    stale_at = now - timedelta(days=70)
    recent_at = now - timedelta(days=1)

    config = {"logic_version": 1, "retention": suffix}
    run = PredictionRun(
        as_of=referenced_at,
        data_cutoff=(referenced_at - timedelta(days=1)).date(),
        target_date=referenced_at.date(),
        model="ensemble",
        model_version=f"book-retention-{suffix}",
        lead_days=1,
        min_samples=60,
        confidence=0.95,
        config_hash=payload_hash(config),
        config=config,
    )

    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_book(market_a, referenced_at, _book(token_a, market_a))
            assert store.record_book(market_a, shadow_at, _book(token_a, market_a))
            assert store.record_book(market_a, plain_old_at, _book(token_a, market_a))
            assert store.record_book(market_a, recent_at, _book(token_a, market_a))
            assert store.record_book(market_b, stale_at, _book(token_b, market_b))
            assert store.record_book(market_c, referenced_at, _book(token_c, market_c))
            assert store.record_book(market_c, plain_old_at, _book(token_c, market_c))

            prediction = _prediction(market_a, token_a, book_at=referenced_at)
            empty_prediction = _prediction(market_c, token_c, book_at=None)
            run_id = store.record_prediction_run(run, [prediction, empty_prediction])
            prediction_id = store.conn.execute(
                """
                SELECT prediction_id FROM bracket_predictions
                WHERE run_id = %s AND market_id = %s
                """,
                (run_id, market_a),
            ).fetchone()[0]
            decision = ShadowDecision(
                run_id=run_id,
                prediction_id=int(prediction_id),
                config_hash=payload_hash(config),
                config=config,
                event_id="event-book-retention",
                station_id="KLAX",
                statistic="highest",
                market_id=market_a,
                yes_token=token_a,
                bracket_label="80°F",
                probability=0.5,
                probability_lcb=0.4,
                book_observed_at=shadow_at,
                best_ask=0.42,
                fill_shares=10.0,
                fill_average_price=0.42,
                fill_notional=4.2,
                fill_fee=0.12,
                fee_per_share=0.012,
                net_edge=0.05,
                decision="BUY",
            )
            assert store.record_shadow_decisions([decision]) == 1

            result = prune(
                store,
                get_spec("book_snapshots"),
                keep=timedelta(days=30),
                batch_size=100,
                apply=True,
            )
            assert result["deleted"] >= 1

            kept = {
                token: sorted(
                    row[0]
                    for row in store.conn.execute(
                        "SELECT observed_at FROM book_snapshots WHERE token_id = %s",
                        (token,),
                    ).fetchall()
                )
                for token in (token_a, token_b, token_c)
            }
            # The book the prediction priced from and the book the shadow
            # decision filled against are both kept, at any age.
            assert kept[token_a] == sorted([referenced_at, shadow_at, recent_at])
            # A token whose data stopped keeps its newest row.
            assert kept[token_b] == [stale_at]
            # An unreferenced old row goes; the newest row of the token stays.
            assert kept[token_c] == [plain_old_at]

            # The newest row of a live token is still the point-in-time answer.
            latest = store.latest_book(token_a)
            assert latest is not None
            assert latest[0] == recent_at
        finally:
            store.conn.execute(
                "DELETE FROM prediction_runs WHERE model_version = %s",
                (run.model_version,),
            )
            store.conn.execute(
                "DELETE FROM book_snapshots WHERE token_id = ANY(%s)",
                ([token_a, token_b, token_c],),
            )
            store.conn.commit()
