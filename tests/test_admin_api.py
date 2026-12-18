from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from polyweather.admin import app as admin_app
from polyweather.admin.app import _safe_next, create_app
from polyweather.admin.config import AdminConfig, AdminConfigError


class FakeStore:
    """Echoes each view's arguments so routing can be asserted."""

    def _view(self, name: str, mode: str, **kwargs: Any) -> dict[str, Any]:
        return {"view": name, "mode": mode, **kwargs}

    def summary(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("summary", mode)

    def events(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("events", mode)

    def positions(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("positions", mode)

    def orders(self, mode: str, now: Any, **filters: Any) -> dict[str, Any]:
        return self._view("orders", mode, **filters)

    def performance(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("performance", mode)

    def journal(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("journal", mode)

    def system(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("system", mode)

    def strategy(self, mode: str, now: Any) -> dict[str, Any]:
        return self._view("strategy", mode)

    def close(self) -> None:
        pass


@pytest.fixture
def app_config() -> AdminConfig:
    return AdminConfig(
        dsn="postgresql://unused",
        password="test-password",
        secret="test-secret-with-enough-entropy",
        host="127.0.0.1",
        port=8080,
        cookie_secure=False,
        session_hours=12,
        allow_anonymous=False,
        api_token=None,
    )


@pytest.fixture
def client(app_config: AdminConfig) -> Iterator[TestClient]:
    app = create_app(app_config, store_factory=FakeStore)
    with TestClient(app) as test_client:
        yield test_client


def test_meta_is_public(client: TestClient) -> None:
    response = client.get("/api/v1/meta")
    assert response.status_code == 200
    assert response.json()["auth_required"] is True
    assert response.json()["version"]
    assert response.headers["cache-control"] == "no-store"


def test_security_headers_forbid_inline_scripts(client: TestClient) -> None:
    response = client.get("/api/v1/meta")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self';" in csp
    assert "script-src 'self' 'unsafe-inline'" not in csp


def test_api_requires_session(client: TestClient) -> None:
    response = client.get("/api/v1/summary")
    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}


def test_login_sets_cookie_and_unlocks_api(client: TestClient) -> None:
    login = client.post("/api/v1/auth/login", json={"password": "test-password", "next": "/paper"})
    assert login.status_code == 200
    assert login.json() == {"next": "/paper"}
    assert "polyweather_admin" in login.cookies

    response = client.get("/api/v1/summary")
    assert response.status_code == 200
    assert response.json() == {"view": "summary", "mode": "paper"}


@pytest.mark.parametrize(
    "view",
    ["summary", "events", "positions", "orders", "performance", "journal", "system", "strategy"],
)
@pytest.mark.parametrize("mode", ["paper", "live"])
def test_views_are_scoped_to_the_requested_mode(client: TestClient, view: str, mode: str) -> None:
    client.post("/api/v1/auth/login", json={"password": "test-password"})
    response = client.get(f"/api/v1/{view}", params={"mode": mode})
    assert response.status_code == 200
    assert response.json()["view"] == view
    assert response.json()["mode"] == mode


def test_unknown_mode_is_rejected(client: TestClient) -> None:
    client.post("/api/v1/auth/login", json={"password": "test-password"})
    assert client.get("/api/v1/summary", params={"mode": "real"}).status_code == 422


def test_order_filters_reach_the_store(client: TestClient) -> None:
    client.post("/api/v1/auth/login", json={"password": "test-password"})
    response = client.get(
        "/api/v1/orders",
        params={
            "mode": "live",
            "city": "Chicago",
            "action": "SELL",
            "status": "error",
            "limit": 25,
        },
    )
    assert response.status_code == 200
    assert response.json() == {
        "view": "orders",
        "mode": "live",
        "city": "Chicago",
        "action": "SELL",
        "status": "error",
        "limit": 25,
    }
    assert client.get("/api/v1/orders", params={"action": "HOLD"}).status_code == 422
    assert client.get("/api/v1/orders", params={"limit": 0}).status_code == 422


def test_bad_password_is_rejected(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={"password": "wrong"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid password."


def test_login_rate_limit(client: TestClient) -> None:
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"password": "wrong"}).status_code == 401
    response = client.post("/api/v1/auth/login", json={"password": "test-password"})
    assert response.status_code == 429
    assert response.headers["retry-after"] == "900"


def test_logout_clears_session(client: TestClient) -> None:
    client.post("/api/v1/auth/login", json={"password": "test-password"})
    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    assert client.get("/api/v1/summary").status_code == 401


def test_cross_origin_login_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"password": "test-password"},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403


def test_anonymous_mode_skips_login() -> None:
    config = AdminConfig(
        dsn="postgresql://unused",
        password=None,
        secret="test-secret-with-enough-entropy",
        host="127.0.0.1",
        port=8080,
        cookie_secure=False,
        session_hours=12,
        allow_anonymous=True,
        api_token=None,
    )
    app = create_app(config, store_factory=FakeStore)
    with TestClient(app) as client:
        assert client.get("/api/v1/summary").status_code == 200


def test_anonymous_and_password_are_mutually_exclusive() -> None:
    config = AdminConfig(
        dsn="postgresql://unused",
        password="test-password",
        secret="test-secret-with-enough-entropy",
        host="127.0.0.1",
        port=8080,
        cookie_secure=False,
        session_hours=12,
        allow_anonymous=True,
        api_token=None,
    )
    with pytest.raises(AdminConfigError, match="cannot be combined"):
        config.validate()


def test_login_page_is_public_and_redirects_when_authenticated(client: TestClient) -> None:
    unauthenticated = client.get("/login", follow_redirects=False)
    assert unauthenticated.status_code in {200, 503}

    client.post("/api/v1/auth/login", json={"password": "test-password"})
    authenticated = client.get("/login", follow_redirects=False)
    assert authenticated.status_code == 303
    assert authenticated.headers["location"] == "/"


@pytest.mark.parametrize(
    "value",
    ["//evil.example", "https://evil.example", "/\\evil.example", "/%0d%0aSet-Cookie:x", ""],
)
def test_safe_next_rejects_external_and_control(value: str) -> None:
    assert _safe_next(value) == "/"


def test_safe_next_keeps_internal_path() -> None:
    assert _safe_next("/paper?tab=open") == "/paper?tab=open"


def test_spa_serves_index_and_immutable_assets(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    app_config: AdminConfig,
) -> None:
    index = tmp_path / "index.html"
    index.write_text("<html>spa</html>")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log('ok')")
    monkeypatch.setattr(admin_app, "WEB_DIST", tmp_path)
    app = create_app(app_config, store_factory=FakeStore)
    with TestClient(app) as client:
        client.post("/api/v1/auth/login", json={"password": "test-password"})
        deep_link = client.get("/models")
        assert deep_link.status_code == 200
        assert deep_link.text == "<html>spa</html>"
        assert deep_link.headers["cache-control"] == "no-store"
        asset = client.get("/assets/app.js")
        assert asset.status_code == 200
        assert asset.text == "console.log('ok')"
        assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_admin_database_url_overrides_pipeline_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADMIN_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("ADMIN_SECRET", "s" * 32)
    monkeypatch.setenv("DATABASE_URL", "postgresql://writer@db/polyweather")
    monkeypatch.setenv("ADMIN_DATABASE_URL", "postgresql://reader@db/polyweather")
    assert AdminConfig.from_env().dsn == "postgresql://reader@db/polyweather"


@pytest.mark.parametrize("secret", [None, "too-short"])
def test_password_mode_requires_a_strong_secret(
    monkeypatch: pytest.MonkeyPatch,
    secret: str | None,
) -> None:
    monkeypatch.delenv("ADMIN_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD", "test-password")
    if secret is None:
        monkeypatch.delenv("ADMIN_SECRET", raising=False)
    else:
        monkeypatch.setenv("ADMIN_SECRET", secret)
    with pytest.raises(AdminConfigError, match="ADMIN_SECRET"):
        AdminConfig.from_env()


def test_readyz_reports_database(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
    class Connection:
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, statement: str) -> None:
            assert statement == "SELECT 1"

    monkeypatch.setattr(admin_app.psycopg, "connect", lambda *args, **kwargs: Connection())
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    assert response.headers["cache-control"] == "no-store"


def test_readyz_reports_database_failure(
    monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("database down: password=secret")

    monkeypatch.setattr(admin_app.psycopg, "connect", fail)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "detail": "Database unavailable",
    }
    assert "secret" not in response.text


def test_api_database_errors_are_generic(
    app_config: AdminConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BrokenStore:
        def summary(self, mode: str, now: Any) -> dict[str, Any]:
            raise psycopg.OperationalError("host=db password=secret")

    app = create_app(app_config, store_factory=BrokenStore)
    with TestClient(app) as test_client, caplog.at_level("ERROR", logger="polyweather.admin"):
        test_client.post("/api/v1/auth/login", json={"password": "test-password"})
        response = test_client.get("/api/v1/summary")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
    assert "secret" not in response.text
    assert any(record.getMessage().startswith("database error on") for record in caplog.records)


def test_spa_assets_are_gzipped(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    app_config: AdminConfig,
) -> None:
    index = tmp_path / "index.html"
    index.write_text("<html>" + ("spa " * 1000) + "</html>")
    monkeypatch.setattr(admin_app, "WEB_DIST", tmp_path)
    app = create_app(app_config, store_factory=FakeStore)
    with TestClient(app) as client:
        client.post("/api/v1/auth/login", json={"password": "test-password"})
        response = client.get("/models", headers={"Accept-Encoding": "gzip"})
        assert response.status_code == 200
        assert response.headers["content-encoding"] == "gzip"


def test_api_requests_are_logged(
    app_config: AdminConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(app_config, store_factory=FakeStore)
    with TestClient(app) as client, caplog.at_level("INFO", logger="polyweather.admin"):
        response = client.get("/api/v1/meta")
    assert response.status_code == 200
    assert any("GET /api/v1/meta -> 200" in record.getMessage() for record in caplog.records)
