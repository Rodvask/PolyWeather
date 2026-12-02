from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from polyweather.admin.app import create_app
from polyweather.admin.config import AdminConfig
from polyweather.admin.store import AdminStore
from polyweather.domain.models import Bracket, BracketKind, SettlementStatistic, Unit
from polyweather.domain.predictions import BracketPrediction, PredictionRun
from polyweather.domain.shadow import ShadowDecision
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DSN = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")


class _ClosingAdminStore(AdminStore):
    def close(self) -> None:
        self.conn.close()


@pytest.fixture(scope="module")
def database() -> None:
    assert DSN is not None
    with PostgresStore(DSN):
        pass


def _config(dsn: str) -> AdminConfig:
    return AdminConfig(
        dsn=dsn,
        password="test-password",
        secret="test-secret-with-enough-entropy",
        host="127.0.0.1",
        port=8080,
        cookie_secure=False,
        session_hours=12,
        allow_anonymous=False,
        api_token=None,
    )


def test_admin_endpoints_execute_all_read_queries(database: None) -> None:
    assert DSN is not None

    def store_factory() -> _ClosingAdminStore:
        conn = psycopg.connect(DSN, autocommit=True)
        return _ClosingAdminStore(conn)

    app = create_app(_config(DSN), store_factory=store_factory)
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"password": "test-password"},
        )
        assert login.status_code == 200
        for endpoint in ("overview", "models", "paper", "data", "ops"):
            response = client.get(f"/api/v1/{endpoint}")
            assert response.status_code == 200, (endpoint, response.text)
            assert isinstance(response.json(), dict)
        assert client.get("/readyz").status_code == 200


def test_admin_store_read_queries_smoke(database: None) -> None:
    assert DSN is not None
    with psycopg.connect(DSN, autocommit=True) as conn:
        store = AdminStore(conn)
        now = datetime.now(UTC)
        for payload in (
            store.overview(now),
            store.models(now),
            store.paper(now),
            store.data(now),
            store.ops(now),
        ):
            assert isinstance(payload, dict)


def test_paper_metrics_count_one_exposure_per_event(database: None) -> None:
    assert DSN is not None
    target = date(2031, 2, 1)
    as_of = datetime(2031, 1, 31, 12, tzinfo=UTC)
    config = {"logic_version": 1}
    bracket = Bracket(
        label="70°F",
        kind=BracketKind.CLOSED,
        low=Decimal("69.5"),
        high=Decimal("70.5"),
        unit=Unit.F,
        width=Decimal("1"),
    )
    prefix = f"test-admin-dedupe-{uuid4().hex}"

    with PostgresStore(DSN) as store:
        try:
            for index in range(2):
                version = f"{prefix}-{index}"
                run = PredictionRun(
                    as_of=as_of,
                    data_cutoff=target - timedelta(days=1),
                    target_date=target,
                    model="ensemble",
                    model_version=version,
                    lead_days=1,
                    min_samples=60,
                    confidence=0.95,
                    config_hash=payload_hash(config),
                    config=config,
                )
                prediction = BracketPrediction(
                    station_id="KLAX",
                    statistic=SettlementStatistic.HIGHEST,
                    event_id="event-admin-dedupe",
                    event_slug="highest-temperature-in-test-on-february-1-2031",
                    market_id=f"market-admin-dedupe-{index}",
                    condition_id=None,
                    yes_token=f"yes-admin-dedupe-{index}",
                    bracket=bracket,
                    forecast_f=Decimal("70"),
                    probability=0.5,
                    probability_lcb=0.4,
                    market_price=None,
                    market_price_source=None,
                    market_price_observed_at=None,
                    edge=None,
                    edge_lcb=None,
                    features_hash=payload_hash({"index": index}),
                )
                run_id = store.record_prediction_run(run, [prediction])
                prediction_id = store.conn.execute(
                    """
                    SELECT prediction_id FROM bracket_predictions
                    WHERE run_id = %s AND market_id = %s
                    """,
                    (run_id, prediction.market_id),
                ).fetchone()[0]
                decision = ShadowDecision(
                    run_id=run_id,
                    prediction_id=int(prediction_id),
                    config_hash=payload_hash(config),
                    config=config,
                    event_id=prediction.event_id,
                    station_id=prediction.station_id,
                    statistic="highest",
                    market_id=prediction.market_id,
                    yes_token=prediction.yes_token,
                    bracket_label="70°F",
                    probability=0.5,
                    probability_lcb=0.4,
                    book_observed_at=as_of,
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

            admin = AdminStore(store.conn)
            summary = admin.paper_summary()
            assert summary["buys"] == 1
            assert len(admin.open_positions()) == 1
            assert admin.paper_by_station()[0]["buys"] == 1
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM prediction_runs WHERE model_version LIKE %s",
                (f"{prefix}%",),
            )
            store.conn.commit()


def test_admin_queries_expose_the_traded_side(database: None) -> None:
    """The paper ledger is not YES-only any more; the API must report the side."""
    assert DSN is not None
    target = date(2031, 3, 1)
    as_of = datetime(2031, 2, 28, 12, tzinfo=UTC)
    config = {"logic_version": 6, "selection": "best_net_edge_per_event"}
    bracket = Bracket(
        label="70°F",
        kind=BracketKind.CLOSED,
        low=Decimal("69.5"),
        high=Decimal("70.5"),
        unit=Unit.F,
        width=Decimal("1"),
    )
    prefix = f"test-admin-side-{uuid4().hex}"

    with PostgresStore(DSN) as store:
        try:
            run = PredictionRun(
                as_of=as_of,
                data_cutoff=target - timedelta(days=1),
                target_date=target,
                model="nowcast",
                model_version=prefix,
                lead_days=1,
                min_samples=60,
                confidence=0.95,
                config_hash=payload_hash(config),
                config=config,
            )
            prediction = BracketPrediction(
                station_id="KLAX",
                statistic=SettlementStatistic.HIGHEST,
                event_id=f"event-{prefix}",
                event_slug=f"highest-temperature-in-test-on-march-1-2031-{prefix}",
                market_id=f"market-{prefix}",
                condition_id=None,
                yes_token=f"yes-{prefix}",
                bracket=bracket,
                forecast_f=Decimal("70"),
                probability=0.35,
                probability_lcb=0.30,
                market_price=None,
                market_price_source=None,
                market_price_observed_at=None,
                edge=None,
                edge_lcb=None,
                features_hash=payload_hash({"prefix": prefix}),
            )
            run_id = store.record_prediction_run(run, [prediction])
            prediction_id = store.conn.execute(
                "SELECT prediction_id FROM bracket_predictions WHERE run_id = %s",
                (run_id,),
            ).fetchone()[0]
            assert (
                store.record_shadow_decisions(
                    [
                        ShadowDecision(
                            run_id=run_id,
                            prediction_id=int(prediction_id),
                            config_hash=payload_hash(config),
                            config=config,
                            event_id=prediction.event_id,
                            station_id="KLAX",
                            statistic="highest",
                            market_id=prediction.market_id,
                            yes_token=prediction.yes_token,
                            bracket_label="70°F",
                            probability=0.65,
                            probability_lcb=0.55,
                            book_observed_at=as_of,
                            best_ask=0.30,
                            fill_shares=20.0,
                            fill_average_price=0.30,
                            fill_notional=6.0,
                            fill_fee=0.21,
                            fee_per_share=0.0105,
                            net_edge=0.24,
                            decision="BUY",
                            side="NO",
                        ),
                    ],
                )
                == 1
            )

            decision_id = int(
                store.conn.execute(
                    "SELECT decision_id FROM shadow_decisions WHERE run_id = %s",
                    (run_id,),
                ).fetchone()[0]
            )
            admin = AdminStore(store.conn)
            decisions = [
                row
                for row in admin.recent_decisions(limit=50)
                if row["decision_id"] == decision_id
            ]
            assert [row["side"] for row in decisions] == ["NO"]
            positions = [
                row
                for row in admin.open_positions()
                if row["decision_id"] == decision_id
            ]
            assert [row["side"] for row in positions] == ["NO"]
        finally:
            store.conn.rollback()
            store.conn.execute(
                "DELETE FROM prediction_runs WHERE model_version = %s",
                (prefix,),
            )
            store.conn.commit()
