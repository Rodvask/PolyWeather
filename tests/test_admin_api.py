from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyweather.admin.app import _safe_next, create_app
from polyweather.admin.config import AdminConfig


class FakeStore:
    def overview(self, now: Any) -> dict[str, Any]:
        return {
            "health": {
                "items": [],
                "counts": {"critical": 0, "warning": 0, "ok": 0},
                "healthy": True,
            },
            "paper": {"pnl": 0, "open_buys": 0, "settled_buys": 0},
            "activity": {"quote_total": 0, "book_total": 0},
            "latest": {},
            "recent_runs": [],
            "recent_decisions": [],
            "champions": [],
            "nowcasts": [],
            "predictions_24h": 0,
            "decisions_24h": 0,
        }

    def models(self, now: Any) -> dict[str, Any]:
        return {"champions": [], "nowcasts": [], "mix": [], "versions": []}

    def paper(self, now: Any) -> dict[str, Any]:
        return {"summary": {}, "decisions": [], "open_positions": [], "by_station": [], "pnl": {}}

    def data(self, now: Any) -> dict[str, Any]:
        return {"health": {}, "counts": {}, "latest": {}, "labels": []}

    def ops(self, now: Any) -> dict[str, Any]:
        return {"checks": [], "schedulers": {}, "drift": None}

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


def test_api_requires_session(client: TestClient) -> None:
    response = client.get("/api/v1/overview")
    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}


def test_login_sets_cookie_and_unlocks_api(client: TestClient) -> None:
    login = client.post("/api/v1/auth/login", json={"password": "test-password", "next": "/paper"})
    assert login.status_code == 200
    assert login.json() == {"next": "/paper"}
    assert "polyweather_admin" in login.cookies

    response = client.get("/api/v1/overview")
    assert response.status_code == 200
    assert response.json()["paper"]["pnl"] == 0


def test_bad_password_is_rejected(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={"password": "wrong"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid password."


def test_login_rate_limit(client: TestClient) -> None:
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"password": "wrong"}).status_code == 401
    response = client.post("/api/v1/auth/login", json={"password": "test-password"})
    assert response.status_code == 429


def test_logout_clears_session(client: TestClient) -> None:
    client.post("/api/v1/auth/login", json={"password": "test-password"})
    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    assert client.get("/api/v1/overview").status_code == 401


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
        assert client.get("/api/v1/overview").status_code == 200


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
