"""Markouts are measured on the YES book, so they must skip NO-side BUYs."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from polyweather.domain.models import Bracket, BracketKind, SettlementStatistic, Unit
from polyweather.domain.predictions import BracketPrediction, PredictionRun
from polyweather.domain.shadow import ShadowDecision
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore
from scripts.markout_report import _rows

DSN = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")


def _seed(store: PostgresStore, *, target_date: date, sides: tuple[str, ...]) -> int:
    prefix = uuid4().hex[:10]
    config = {"logic_version": 6}
    run = PredictionRun(
        as_of=datetime(2033, 1, 2, 12, tzinfo=UTC),
        data_cutoff=target_date - timedelta(days=1),
        target_date=target_date,
        model="nowcast",
        model_version=f"markout-{prefix}",
        lead_days=1,
        min_samples=60,
        confidence=0.95,
        config_hash=payload_hash(config),
        config=config,
    )
    predictions = [
        BracketPrediction(
            station_id="KLAX",
            statistic=SettlementStatistic.HIGHEST,
            event_id=f"event-markout-{prefix}-{index}",
            event_slug=f"highest-temperature-in-test-{prefix}-{index}",
            market_id=f"market-markout-{prefix}-{index}",
            condition_id=None,
            yes_token=f"yes-markout-{prefix}-{index}",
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
            market_price=None,
            market_price_source=None,
            market_price_observed_at=None,
            edge=None,
            edge_lcb=None,
            features_hash=payload_hash({"index": index}),
        )
        for index, _side in enumerate(sides)
    ]
    run_id = store.record_prediction_run(run, predictions)
    prediction_ids = [
        int(row[0])
        for row in store.conn.execute(
            "SELECT prediction_id FROM bracket_predictions WHERE run_id = %s "
            "ORDER BY prediction_id",
            (run_id,),
        ).fetchall()
    ]
    decisions = [
        ShadowDecision(
            run_id=run_id,
            prediction_id=prediction_id,
            config_hash=run.config_hash,
            config=config,
            event_id=predictions[index].event_id,
            station_id="KLAX",
            statistic="highest",
            market_id=predictions[index].market_id,
            yes_token=predictions[index].yes_token,
            bracket_label="80°F",
            probability=0.5 if side == "YES" else 0.5,
            probability_lcb=0.4 if side == "YES" else 0.6,
            book_observed_at=datetime(2033, 1, 2, 21, tzinfo=UTC),
            best_ask=0.45,
            fill_shares=10.0,
            fill_average_price=0.45,
            fill_notional=4.5,
            fill_fee=0.12,
            fee_per_share=0.012,
            net_edge=0.05,
            decision="BUY",
            side=side,
        )
        for index, (prediction_id, side) in enumerate(zip(prediction_ids, sides, strict=True))
    ]
    store.record_shadow_decisions(decisions)
    return run_id


def test_markout_rows_skip_no_side_buys() -> None:
    assert DSN is not None
    target = date(2033, 1, 3)
    with PostgresStore(DSN) as store:
        try:
            _seed(store, target_date=target, sides=("YES", "NO"))
            rows, missing, decisions = _rows(
                store,
                start=target,
                end=target,
                horizons=(5,),
                max_quote_gap_seconds=60,
            )
            assert decisions == 1
            assert rows == []
            assert missing == {5: 1}
        finally:
            store.conn.rollback()


def test_markout_skips_every_row_when_only_the_no_side_traded() -> None:
    assert DSN is not None
    target = date(2033, 1, 4)
    with PostgresStore(DSN) as store:
        try:
            _seed(store, target_date=target, sides=("NO",))
            rows, missing, decisions = _rows(
                store,
                start=target,
                end=target,
                horizons=(5,),
                max_quote_gap_seconds=60,
            )
            assert decisions == 0
            assert rows == []
            assert missing == {5: 0}
        finally:
            store.conn.rollback()
