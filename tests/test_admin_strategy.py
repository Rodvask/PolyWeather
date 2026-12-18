from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from polyweather.admin.app import create_app
from polyweather.admin.config import AdminConfig
from polyweather.admin.store import AdminStore
from polyweather.admin.strategy import config_diff
from polyweather.storage.postgres import apply_migrations

DSN = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")

NOW = datetime(2031, 3, 10, 18, 0, tzinfo=UTC)
# The API reads the wall clock: the station window is relative to the real date.
TODAY = datetime.now(UTC).date()
ENGINE_TABLES = (
    "engine_orders",
    "engine_positions",
    "engine_cycles",
    "engine_event_state",
    "engine_accounts",
)
BASE = {
    "mode": "paper",
    "bankroll": 100.0,
    "stations": None,
    "max_open_tail": 0.1,
    "policy": {"min_prob": 0.8, "min_edge": 0.05},
}


def test_config_diff_flattens_policy_and_tells_kinds_apart() -> None:
    after = {
        "mode": "paper",
        "bankroll": 100,
        "stations": ["KORD"],
        "policy": {"min_prob": 0.85, "min_edge": 0.05},
        "notifications": True,
    }
    assert config_diff(BASE, after) == [
        {"key": "max_open_tail", "kind": "removed", "old": 0.1, "new": None},
        {"key": "notifications", "kind": "added", "old": None, "new": True},
        {"key": "policy.min_prob", "kind": "changed", "old": 0.8, "new": 0.85},
        {"key": "stations", "kind": "changed", "old": None, "new": ["KORD"]},
    ]
    assert config_diff(BASE, dict(BASE)) == []


@pytest.fixture(scope="module")
def migrated() -> None:
    assert DSN is not None
    with psycopg.connect(DSN) as conn:
        apply_migrations(conn)


@pytest.fixture
def conn(migrated: None) -> Iterator[psycopg.Connection[Any]]:
    """A transaction with empty engine tables, rolled back after the test."""
    assert DSN is not None
    with psycopg.connect(DSN) as connection:
        for table in ENGINE_TABLES:
            connection.execute(f"DELETE FROM {table}")
        connection.execute(
            "INSERT INTO engine_accounts (mode, bankroll, started_at) VALUES ('paper', 100, %s)",
            (NOW - timedelta(days=2),),
        )
        try:
            yield connection
        finally:
            connection.rollback()


def _client(conn: psycopg.Connection[Any]) -> TestClient:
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
    return TestClient(create_app(config, store_factory=lambda: AdminStore(conn)))


def _cycle(
    conn: psycopg.Connection[Any],
    finished_at: datetime,
    *,
    cash: float = 100.0,
    exposure: float = 0.0,
    mark_value: float = 0.0,
    config: dict[str, Any] | None = None,
    mode: str = "paper",
    placeholder: bool = False,
) -> int:
    started_at = finished_at if placeholder else finished_at - timedelta(seconds=4)
    row = conn.execute(
        """
        INSERT INTO engine_cycles (mode, started_at, finished_at, events, candidates,
            orders, halted, cash, exposure, mark_value, equity, errors, config)
        VALUES (%s, %s, %s, 0, 0, 0, false, %s, %s, %s, %s, '[]', %s)
        RETURNING cycle_id
        """,
        (
            mode,
            started_at,
            finished_at,
            cash,
            exposure,
            mark_value,
            cash + mark_value,
            Jsonb(BASE if config is None else config),
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


@needs_db
def test_equity_split_separates_realized_from_marked(conn: psycopg.Connection[Any]) -> None:
    start = NOW - timedelta(hours=10)
    # (cash, exposure, mark value): buy 20 marked at 12, sell for 25, buy 10 marked
    # at 4, then close it for 7.
    for hour, (cash, exposure, mark) in enumerate(
        [(100, 0, 0), (80, 20, 12), (105, 0, 0), (95, 10, 4), (102, 0, 0)],
    ):
        _cycle(conn, start + timedelta(hours=hour), cash=cash, exposure=exposure, mark_value=mark)
    # An in-progress placeholder and another mode never count.
    _cycle(conn, start + timedelta(hours=5), cash=0, placeholder=True)
    _cycle(conn, start + timedelta(hours=2), cash=50, mode="live")

    with _client(conn) as client:
        paper = client.get("/api/v1/performance", params={"mode": "paper"}).json()
        live = client.get("/api/v1/performance", params={"mode": "live"}).json()

    split = paper["equity_split"]
    assert [point["realized"] for point in split["points"]] == [100, 100, 105, 105, 102]
    assert [point["marked"] for point in split["points"]] == [100, 92, 105, 99, 102]
    assert [point["drawdown"] for point in split["points"]] == [0, 0, 0, 0, -3]
    assert split["realized"] == 102
    assert split["marked"] == 102
    assert split["max_drawdown"] == pytest.approx(-3)
    assert split["max_drawdown_pct"] == pytest.approx(-3 / 105)
    assert split["marked_max_drawdown"] == pytest.approx(-8)
    assert split["marked_max_drawdown_pct"] == pytest.approx(-0.08)
    assert [point["realized"] for point in live["equity_split"]["points"]] == [50]

    conn.execute("DELETE FROM engine_cycles")
    with _client(conn) as client:
        empty = client.get("/api/v1/performance", params={"mode": "paper"}).json()
    assert empty["equity_split"] == {
        "points": [],
        "realized": None,
        "marked": None,
        "max_drawdown": None,
        "max_drawdown_pct": None,
        "marked_max_drawdown": None,
        "marked_max_drawdown_pct": None,
    }


@needs_db
def test_strategy_reports_latest_config_and_its_changes(conn: psycopg.Connection[Any]) -> None:
    start = NOW - timedelta(hours=10)
    tighter = {**BASE, "policy": {"min_prob": 0.85, "min_edge": 0.05}, "notifications": True}
    first = _cycle(conn, start)
    _cycle(conn, start + timedelta(hours=1))
    tightened = _cycle(conn, start + timedelta(hours=2), config=tighter)
    # A placeholder carries the default empty config and must not read as a change.
    _cycle(conn, start + timedelta(hours=3), config={}, placeholder=True)
    _cycle(conn, start + timedelta(hours=4), config=tighter)
    reverted = _cycle(conn, start + timedelta(hours=5))
    _cycle(conn, start + timedelta(hours=6), config={**BASE, "mode": "live"}, mode="live")
    conn.execute(
        """
        INSERT INTO engine_event_state (event_id, updated_at, event_slug, station_id, icao,
            city, target_date, unit, local_time, status)
        VALUES ('e1', %(now)s, 'e1', 'ORD', 'KORD', 'Chicago', %(today)s, 'F', '12:00', 'ok'),
               ('e2', %(now)s, 'e2', 'ORD', 'KORD', 'Chicago', %(old)s, 'F', '12:00', 'closed'),
               ('e3', %(now)s, 'e3', 'LHR', 'EGLL', 'London', %(today)s, 'C', '18:00',
                'stale_obs')
        """,
        {"now": NOW, "today": TODAY, "old": TODAY - timedelta(days=30)},
    )

    with _client(conn) as client:
        payload = client.get("/api/v1/strategy", params={"mode": "paper"}).json()
        live = client.get("/api/v1/strategy", params={"mode": "live"}).json()

    assert payload["config"] == BASE
    assert payload["config_cycle_id"] == reverted
    assert payload["account"]["bankroll"] == 100
    assert payload["defaults"]["policy"]["min_prob"] == 0.8
    history = payload["history"]
    assert [entry["cycle_id"] for entry in history] == [reverted, tightened, first]
    assert history[0]["changes"] == [
        {"key": "notifications", "kind": "removed", "old": True, "new": None},
        {"key": "policy.min_prob", "kind": "changed", "old": 0.85, "new": 0.8},
    ]
    assert history[1]["changes"] == [
        {"key": "notifications", "kind": "added", "old": None, "new": True},
        {"key": "policy.min_prob", "kind": "changed", "old": 0.8, "new": 0.85},
    ]
    assert history[2]["initial"] is True
    assert history[2]["changes"] == []
    assert [(s["icao"], s["events"], s["priced"]) for s in payload["stations"]] == [
        ("KORD", 1, 1),
        ("EGLL", 1, 0),
    ]
    assert live["config"]["mode"] == "live"
    assert len(live["history"]) == 1

    conn.execute("DELETE FROM engine_cycles")
    with _client(conn) as client:
        empty = client.get("/api/v1/strategy", params={"mode": "paper"}).json()
    assert empty["config"] is None
    assert empty["config_at"] is None
    assert empty["history"] == []
    assert empty["consensus_brake"] is None


@needs_db
def test_strategy_reports_the_active_consensus_brake_and_its_losses(
    conn: psycopg.Connection[Any],
) -> None:
    reset_at = NOW - timedelta(hours=4)
    config = {
        **BASE,
        "strategy": "consensus",
        "consensus_reset_at": reset_at.isoformat(),
        "consensus_brake": {"max_losses": 2, "recent": 10, "drawdown": 0.15},
    }
    _cycle(conn, NOW, config=config)
    for index, (closed, pnl, city) in enumerate(
        [
            (reset_at - timedelta(minutes=30), -4.0, "Old loss"),
            (reset_at + timedelta(hours=1), -5.4, "Miami"),
            (reset_at + timedelta(hours=2), -5.3, "Manila"),
        ]
    ):
        token = f"t{index}"
        conn.execute(
            """
            INSERT INTO engine_positions (mode, token_id, event_id, event_slug, station_id,
                city, target_date, market_id, bracket_label, side, shares, cost,
                realized_pnl, status, opened_at, updated_at, closed_at)
            VALUES ('paper', %s, %s, 's', 'st', %s, '2031-03-10', %s, '13°C', 'NO', 5, 0,
                    %s, 'settled', %s, %s, %s)
            """,
            (token, f"e{index}", city, f"m{index}", pnl, reset_at, closed, closed),
        )
        conn.execute(
            """
            INSERT INTO engine_orders (mode, created_at, event_id, event_slug, station_id,
                city, target_date, market_id, bracket_label, token_id, side, action, reason,
                prob, prob_lcb, limit_price, requested_shares, filled_shares, status)
            VALUES ('paper', %s, 'e', 's', 'st', 'c', '2031-03-10', 'm', 'l', %s, 'NO',
                    'BUY', 'consensus: p=0.97 market=0.91', 0.97, 0.95, 0.9, 5, 5, 'filled')
            """,
            (reset_at, token),
        )
    with _client(conn) as client:
        payload = client.get("/api/v1/strategy", params={"mode": "paper"}).json()
    brake = payload["consensus_brake"]
    assert brake["active"] is True
    assert brake["reason"] == "2 losses in the last 2 consensus positions"
    assert brake["reset_at"] == reset_at.isoformat()
    assert brake["considered"] == 2
    assert brake["total_results"] == 2
    assert [(loss["city"], loss["pnl"]) for loss in brake["losses"]] == [
        ("Manila", -5.3),
        ("Miami", -5.4),
    ]
