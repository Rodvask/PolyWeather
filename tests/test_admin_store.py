from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from polyweather.admin.app import create_app
from polyweather.admin.config import AdminConfig
from polyweather.admin.store import AdminStore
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
