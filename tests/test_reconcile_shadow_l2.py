"""L2 reconciliation replays the YES book, so it must select YES BUYs only."""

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
from scripts.reconcile_shadow_l2 import _buy_decisions

DSN = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")


def _seed(store: PostgresStore) -> int:
    prefix = uuid4().hex[:10]
    config = {"logic_version": 6}
    target = date(2033, 2, 1)
    run = PredictionRun(
        as_of=datetime(2033, 1, 31, 12, tzinfo=UTC),
        data_cutoff=target - timedelta(days=1),
        target_date=target,
        model="nowcast",
        model_version=f"reconcile-{prefix}",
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
            event_id=f"event-reconcile-{prefix}-{label}",
            event_slug=f"highest-temperature-in-test-{prefix}-{label}",
            market_id=f"market-reconcile-{prefix}-{label}",
            condition_id=None,
            yes_token=f"yes-reconcile-{prefix}-{label}",
            bracket=Bracket(
                label=f"{label}°F",
                kind=BracketKind.CLOSED,
                low=Decimal(label),
                high=Decimal(label) + Decimal("1"),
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
            features_hash=payload_hash({"label": label}),
        )
        for label in ("70", "71", "72")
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
    specs = (("YES", "BUY"), ("NO", "BUY"), ("YES", "NO_EDGE"))
    decisions = [
        ShadowDecision(
            run_id=run_id,
            prediction_id=prediction_id,
            config_hash=run.config_hash,
            config=config,
            event_id=prediction.event_id,
            station_id="KLAX",
            statistic="highest",
            market_id=prediction.market_id,
            yes_token=prediction.yes_token,
            bracket_label=prediction.bracket.label,
            probability=0.5,
            probability_lcb=0.4,
            book_observed_at=datetime(2033, 1, 31, 11, tzinfo=UTC),
            best_ask=0.45,
            fill_shares=10.0,
            fill_average_price=0.45,
            fill_notional=4.5,
            fill_fee=0.12,
            fee_per_share=0.012,
            net_edge=0.05,
            decision=decision,
            side=side,
        )
        for prediction_id, prediction, (side, decision) in zip(
            prediction_ids,
            predictions,
            specs,
            strict=True,
        )
    ]
    store.record_shadow_decisions(decisions)
    return run_id


def test_buy_decisions_selects_only_yes_side_buys() -> None:
    assert DSN is not None
    with PostgresStore(DSN) as store:
        try:
            run_id = _seed(store)
            rows = _buy_decisions(store, run_id=run_id)
            assert len(rows) == 1
            # decision_id, run_id, yes_token, market_id, bracket_label, ...
            assert rows[0][2].startswith("yes-reconcile-")
            assert rows[0][4] == "70°F"
        finally:
            store.conn.rollback()
