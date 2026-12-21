from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from polyweather.admin.app import create_app
from polyweather.admin.config import AdminConfig
from polyweather.admin.store import AdminStore
from polyweather.storage.postgres import apply_migrations

DSN = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")

NOW = datetime(2031, 3, 10, 18, 0, tzinfo=UTC)
TODAY = date(2031, 3, 10)
ENGINE_TABLES = (
    "engine_orders",
    "engine_positions",
    "engine_cycles",
    "engine_event_state",
    "engine_accounts",
)
VIEWS = ("summary", "events", "positions", "orders", "performance", "journal", "system")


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
        try:
            yield connection
        finally:
            connection.rollback()


def _config() -> AdminConfig:
    return AdminConfig(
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


def _cycle(
    conn: psycopg.Connection[Any],
    mode: str,
    finished_at: datetime,
    equity: float,
    *,
    errors: list[str] | None = None,
    config: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO engine_cycles (mode, started_at, finished_at, events, candidates,
            orders, halted, cash, exposure, mark_value, equity, errors, config)
        VALUES (%s, %s, %s, 3, 2, 1, false, %s, 0, 0, %s, %s, %s)
        """,
        (
            mode,
            finished_at - timedelta(seconds=4),
            finished_at,
            equity,
            equity,
            Jsonb(errors or []),
            Jsonb(config or {}),
        ),
    )


def _position(
    conn: psycopg.Connection[Any],
    token: str,
    *,
    mode: str = "paper",
    city: str = "Chicago",
    event_id: str = "evt-chi",
    market_id: str,
    label: str,
    side: str,
    shares: float,
    cost: float,
    realized: float = 0.0,
    status: str = "open",
    closed_at: datetime | None = None,
    mark_bid: float | None = None,
    settle_value: float | None = None,
    opened_at: datetime = NOW - timedelta(hours=6),
) -> None:
    conn.execute(
        """
        INSERT INTO engine_positions (mode, token_id, event_id, event_slug, station_id,
            city, target_date, market_id, bracket_label, side, shares, cost,
            realized_pnl, status, opened_at, updated_at, closed_at, mark_bid, mark_at,
            settle_value)
        VALUES (%s, %s, %s, %s, 'st', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s)
        """,
        (
            mode,
            token,
            event_id,
            event_id,
            city,
            TODAY,
            market_id,
            label,
            side,
            shares,
            cost,
            realized,
            status,
            opened_at,
            NOW,
            closed_at,
            mark_bid,
            NOW if mark_bid is not None else None,
            settle_value,
        ),
    )


def _order(
    conn: psycopg.Connection[Any],
    token: str,
    action: str,
    *,
    mode: str = "paper",
    city: str = "Chicago",
    side: str = "YES",
    filled: float,
    price: float | None,
    fee: float = 0.0,
    status: str = "filled",
    created_at: datetime = NOW - timedelta(hours=1),
    prob: float = 0.6,
    reason: str = "edge",
) -> None:
    conn.execute(
        """
        INSERT INTO engine_orders (mode, created_at, event_id, event_slug, station_id, city,
            target_date, market_id, bracket_label, token_id, side, action, reason, prob,
            prob_lcb, limit_price, requested_shares, filled_shares, avg_price, fee, status)
        VALUES (%s, %s, 'evt', 'evt', 'st', %s, %s, 'm', 'b', %s, %s, %s, %s, %s,
                0.5, 0.5, %s, %s, %s, %s, %s)
        """,
        (
            mode,
            created_at,
            city,
            TODAY,
            token,
            side,
            action,
            reason,
            prob,
            filled,
            filled,
            price,
            fee,
            status,
        ),
    )


@pytest.fixture
def book(conn: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    conn.execute(
        "INSERT INTO engine_accounts (mode, bankroll, started_at) VALUES ('paper', 100, %s)",
        (NOW - timedelta(days=2),),
    )
    _cycle(conn, "paper", datetime(2031, 3, 9, 12, tzinfo=UTC), 100)
    _cycle(conn, "paper", datetime(2031, 3, 9, 23, tzinfo=UTC), 104)
    _cycle(conn, "paper", datetime(2031, 3, 10, 10, tzinfo=UTC), 98)
    _cycle(
        conn,
        "paper",
        NOW - timedelta(minutes=1),
        101,
        errors=["book timeout"],
        config={"edge_min": 0.05, "max_open_tail": 0.04, "strategy": "consensus"},
    )
    _cycle(conn, "live", NOW - timedelta(minutes=1), 20)

    brackets = [
        # No YES quotes: the market price comes from the NO book (1 - 0.50).
        {
            "label": "66+",
            "market_id": "m66",
            "lower": 66,
            "upper": None,
            "p": 0.1,
            "no_bid": 0.48,
            "no_ask": 0.52,
        },
        {
            "label": "<=61",
            "market_id": "m61",
            "lower": None,
            "upper": 61,
            "p": 0.0,
            "yes_ask": 0.01,
            "resolved_yes": False,
        },
        {
            "label": "64-65",
            "market_id": "m64",
            "lower": 64,
            "upper": 65,
            "p": 0.7,
            "yes_bid": 0.62,
            "yes_ask": 0.66,
        },
        {
            "label": "62-63",
            "market_id": "m62",
            "lower": 62,
            "upper": 63,
            "p": 0.0,
            "yes_bid": 0.3,
            "yes_ask": 0.4,
        },
    ]
    conn.execute(
        """
        INSERT INTO engine_event_state (event_id, updated_at, event_slug, station_id, icao,
            city, target_date, unit, local_time, max_so_far, current_temp, last_obs_at,
            analog_days, open_tail, high_turned, status, brackets)
        VALUES ('evt-chi', %s, 'chicago-high', 'st', 'ZTST', 'Chicago', %s, 'F', '12:00',
                64, 63, %s, 40, 0.05, true, 'ok', %s)
        """,
        (NOW, TODAY, NOW - timedelta(hours=1), Jsonb(brackets)),
    )
    conn.execute(
        """
        INSERT INTO metar_reports (station_icao, observed_at_utc, report_type, raw, temp_c,
            dewpoint_c, is_correction, source, fetched_at, raw_hash)
        VALUES ('ZTST', %s, 'METAR', 'ZTST raw', 17.2, 5, false, 'test', %s, 'admin-test')
        """,
        (NOW - timedelta(hours=1), NOW - timedelta(minutes=55)),
    )

    _position(
        conn,
        "tok-a",
        market_id="m64",
        label="64-65",
        side="YES",
        shares=10,
        cost=4.2,
        mark_bid=0.55,
    )
    _position(conn, "tok-b", market_id="m66", label="66+", side="NO", shares=5, cost=3.0)
    _position(
        conn,
        "tok-c",
        market_id="m62",
        label="62-63",
        side="YES",
        shares=0,
        cost=0,
        realized=1.5,
        status="closed",
        closed_at=NOW - timedelta(hours=3),
    )
    _position(
        conn,
        "tok-d",
        city="Denver",
        event_id="evt-den",
        market_id="d1",
        label="50-51",
        side="NO",
        shares=0,
        cost=0,
        realized=-4.0,
        status="settled",
        closed_at=datetime(2031, 3, 9, 20, tzinfo=UTC),
        settle_value=0,
        opened_at=datetime(2031, 3, 9, 15, tzinfo=UTC),
    )
    _position(
        conn,
        "tok-live",
        mode="live",
        market_id="m64",
        label="64-65",
        side="YES",
        shares=3,
        cost=1.0,
        mark_bid=0.9,
    )

    _order(conn, "tok-a", "BUY", filled=10, price=0.41, fee=0.1, prob=0.82)
    _order(conn, "tok-b", "BUY", side="NO", filled=5, price=0.6, prob=0.75)
    _order(
        conn,
        "tok-c",
        "BUY",
        filled=10,
        price=0.40,
        fee=0.1,
        prob=0.86,
        created_at=NOW - timedelta(hours=2),
    )
    _order(
        conn,
        "tok-c",
        "SELL",
        filled=10,
        price=0.56,
        prob=0.3,
        reason="take_profit: bid=0.560 p=0.300 avg=0.560",
    )
    _order(
        conn,
        "tok-d",
        "BUY",
        city="Denver",
        side="NO",
        filled=5,
        price=0.8,
        prob=0.93,
        created_at=datetime(2031, 3, 9, 15, tzinfo=UTC),
    )
    _order(conn, "tok-x", "BUY", filled=0, price=None, status="rejected", prob=0.99)
    _order(conn, "tok-live", "BUY", mode="live", filled=3, price=0.33)
    return conn


def test_every_view_has_an_empty_state(conn: psycopg.Connection[Any]) -> None:
    app = create_app(_config(), store_factory=lambda: AdminStore(conn))
    with TestClient(app) as client:
        payloads = {}
        for view in VIEWS:
            response = client.get(f"/api/v1/{view}", params={"mode": "live"})
            assert response.status_code == 200, (view, response.text)
            payloads[view] = response.json()

    summary = payloads["summary"]
    assert summary["account"] is None
    assert summary["last_cycle"] is None
    assert summary["curve"] == []
    assert summary["kpis"]["equity"] is None
    assert summary["kpis"]["open_positions"] == 0
    assert payloads["events"]["events"] == []
    assert payloads["positions"]["open"] == []
    assert payloads["positions"]["history"] == []
    assert payloads["orders"]["orders"] == []
    assert payloads["orders"]["facets"]["total"] == 0
    performance = payloads["performance"]
    assert performance["totals"]["trades"] == 0
    assert performance["totals"]["win_rate"] is None
    assert performance["daily"] == []
    assert performance["by_city"] == []
    journal = payloads["journal"]
    assert journal["trades"] == []
    assert journal["facets"]["total"] == 0
    assert journal["calibration"]["totals"]["trades"] == 0
    assert journal["calibration"]["totals"]["win_rate"] is None
    assert [bucket["trades"] for bucket in journal["calibration"]["buckets"]] == [0, 0, 0, 0]
    system = payloads["system"]
    assert system["cycles"] == []
    assert system["config"] is None
    assert system["metar"] == []
    assert system["stats_24h"]["cycles"] == 0


def test_summary_derives_cash_equity_and_today_pnl(book: psycopg.Connection[Any]) -> None:
    summary = AdminStore(book).summary("paper", NOW)
    kpis = summary["kpis"]
    assert kpis["exposure"] == pytest.approx(7.2)
    assert kpis["realized_pnl"] == pytest.approx(-2.5)
    assert kpis["cash"] == pytest.approx(90.3)
    assert kpis["mark_value"] == pytest.approx(5.5)
    assert kpis["unrealized_pnl"] == pytest.approx(1.3)
    assert kpis["unmarked_positions"] == 1
    # The unmarked NO position counts at cost.
    assert kpis["equity"] == pytest.approx(98.8)
    assert kpis["pnl_today"] == pytest.approx(98.8 - 104)
    assert kpis["realized_today"] == pytest.approx(1.5)
    assert kpis["open_positions"] == 2
    assert kpis["orders_today"] == 5
    assert summary["last_cycle"]["errors"] == ["book timeout"]
    assert summary["last_cycle"]["age_s"] == pytest.approx(60)
    assert summary["last_cycle"]["strategy"] == "consensus"
    assert [point["equity"] for point in summary["curve"]] == [100, 104, 98, 101]


def test_unfinished_cycle_placeholders_are_ignored(book: psycopg.Connection[Any]) -> None:
    store = AdminStore(book)
    before = {
        "summary": store.summary("paper", NOW),
        "performance": store.performance("paper", NOW),
        "system": store.system("paper", NOW),
        "max_open_tail": store.max_open_tail("paper"),
    }
    # The engine inserts each cycle with zero placeholders and finished_at = started_at,
    # then fills it in: one placeholder just before midnight (the day-open baseline)
    # and one as the newest row.
    for started in (datetime(2031, 3, 9, 23, 59, tzinfo=UTC), NOW):
        book.execute(
            """
            INSERT INTO engine_cycles (mode, started_at, finished_at, events, candidates,
                orders, halted, cash, exposure, mark_value, equity, errors, config)
            VALUES ('paper', %s, %s, 0, 0, 0, false, 0, 0, 0, 0, '[]', '{}')
            """,
            (started, started),
        )
    after = {
        "summary": store.summary("paper", NOW),
        "performance": store.performance("paper", NOW),
        "system": store.system("paper", NOW),
        "max_open_tail": store.max_open_tail("paper"),
    }
    assert after == before
    assert after["summary"]["kpis"]["pnl_today"] == pytest.approx(98.8 - 104)
    assert after["summary"]["last_cycle"]["equity"] == 101
    assert after["performance"]["totals"]["equity"] == 101
    assert after["performance"]["totals"]["max_drawdown"] == pytest.approx(-6)
    assert len(after["system"]["cycles"]) == 4
    assert after["max_open_tail"] == 0.04


def test_events_mark_dead_brackets_and_join_positions(book: psycopg.Connection[Any]) -> None:
    payload = AdminStore(book).events("paper", NOW)
    (event,) = payload["events"]
    brackets = event["brackets"]
    assert [b["label"] for b in brackets] == ["<=61", "62-63", "64-65", "66+"]
    assert [b["dead"] for b in brackets] == [True, True, False, False]
    assert [b["contains_max"] for b in brackets] == [False, False, True, False]
    assert brackets[2]["positions"] == [
        {
            "side": "YES",
            "shares": 10.0,
            "cost": 4.2,
            "avg_cost": pytest.approx(0.42),
            "mark_bid": 0.55,
            "unrealized_pnl": pytest.approx(1.3),
        },
    ]
    assert brackets[3]["positions"][0]["side"] == "NO"
    assert event["positions"] == 2
    assert event["exposure"] == pytest.approx(7.2)
    assert brackets[0]["resolved_yes"] is False
    assert brackets[1]["resolved_yes"] is None
    # Paper's latest cycle gates at 4%, so a 5% open tail is not anchored.
    assert payload["max_open_tail"] == 0.04
    assert event["open_tail"] == pytest.approx(0.05)
    assert event["anchored"] is False
    # Market-implied YES: none without a two-sided book, the YES mid, else 1 - NO mid.
    assert [b["market_p"] for b in brackets] == [
        None,
        pytest.approx(0.35),
        pytest.approx(0.64),
        pytest.approx(0.5),
    ]
    assert [b["gap"] for b in brackets] == [
        None,
        pytest.approx(-0.35),
        pytest.approx(0.06),
        pytest.approx(-0.4),
    ]
    assert payload["disagreement_gap"] == 0.25
    # The 66+ bracket disagrees, but paper does not trade this unanchored event.
    assert event["disagreement"] is False

    live = AdminStore(book).events("live", NOW)
    # Live's cycle carries no gate: the engine default (10%) applies.
    assert live["events"][0]["anchored"] is True
    assert [len(b["positions"]) for b in live["events"][0]["brackets"]] == [0, 0, 1, 0]
    assert live["events"][0]["disagreement"] is True

    # Still at the day's high: the engine waits, so the event is not tradable.
    book.execute("UPDATE engine_event_state SET high_turned = false")
    (rising,) = AdminStore(book).events("live", NOW)["events"]
    assert rising["high_turned"] is False
    assert rising["anchored"] is False
    assert rising["disagreement"] is False


def test_positions_split_open_and_history_with_roi(book: psycopg.Connection[Any]) -> None:
    payload = AdminStore(book).positions("paper", NOW)
    assert [row["token_id"] for row in payload["open"]] == ["tok-a", "tok-b"]
    assert [row["token_id"] for row in payload["history"]] == ["tok-c", "tok-d"]
    closed = payload["history"][0]
    assert closed["entry_price"] == pytest.approx(0.41)
    assert closed["exit_price"] == pytest.approx(0.56)
    assert closed["roi"] == pytest.approx(1.5 / 4.1)
    assert payload["history"][1]["exit_price"] == 0
    held = payload["open"][0]
    assert held["unrealized_pct"] == pytest.approx(1.3 / 4.2)
    assert held["age_s"] == pytest.approx(6 * 3600)
    assert closed["exit_reason"] == "take_profit"
    assert payload["history"][1]["exit_reason"] is None
    risk = payload["totals"]["risk"]
    assert (risk["trades"], risk["wins"], risk["losses"]) == (2, 1, 1)
    assert (risk["avg_win"], risk["avg_loss"]) == pytest.approx((1.5, 4.0))
    assert risk["profit_factor"] == pytest.approx(1.5 / 4.0)


def test_journal_rows_and_own_trade_calibration(book: psycopg.Connection[Any]) -> None:
    payload = AdminStore(book).journal("paper", NOW)
    trades = {row["token_id"]: row for row in payload["trades"]}
    # Newest lifecycle first; the rejected tok-x order never opened a position.
    assert list(trades) == ["tok-a", "tok-b", "tok-c", "tok-d"]

    held = trades["tok-a"]
    assert (held["exit"], held["outcome"], held["roi"]) == ("open", "open", None)
    assert held["entry_prob"] == pytest.approx(0.82)
    # Entry price is the fill notional per share; invested also carries the fee.
    assert held["entry_price"] == pytest.approx(0.41)
    assert held["invested"] == pytest.approx(4.2)

    sold = trades["tok-c"]
    # The SELL's own prob does not replace the first BUY's.
    assert sold["entry_prob"] == pytest.approx(0.86)
    assert sold["entry_price"] == pytest.approx(0.40)
    assert (sold["exit"], sold["exit_reason"], sold["outcome"]) == ("sold", "take_profit", "win")
    assert sold["realized_pnl"] == pytest.approx(1.5)
    assert sold["roi"] == pytest.approx(1.5 / 4.1)

    settled = trades["tok-d"]
    assert (settled["exit"], settled["exit_reason"], settled["outcome"]) == (
        "settled_lost",
        None,
        "loss",
    )
    assert settled["roi"] == pytest.approx(-1.0)

    assert payload["facets"] == {
        "cities": {"Chicago": 3, "Denver": 1},
        "outcomes": {"open": 2, "win": 1, "loss": 1},
        "total": 4,
    }
    calibration = payload["calibration"]
    assert [(b["lo"], b["hi"], b["trades"], b["wins"]) for b in calibration["buckets"]] == [
        (0.8, 0.85, 0, 0),
        (0.85, 0.9, 1, 1),
        (0.9, 0.95, 1, 0),
        (0.95, 1.0, 0, 0),
    ]
    assert calibration["buckets"][2]["avg_entry_price"] == pytest.approx(0.8)
    totals = calibration["totals"]
    assert totals["win_rate"] == 0.5
    assert totals["avg_p"] == pytest.approx(0.895)
    assert totals["avg_entry_price"] == pytest.approx(0.6)
    assert totals["realized_pnl"] == pytest.approx(-2.5)

    # A later top-up keeps the first fill's probability and averages the price.
    _order(book, "tok-a", "BUY", filled=10, price=0.5, prob=0.99, created_at=NOW)
    topped = AdminStore(book).journal("paper", NOW)["trades"][0]
    assert topped["entry_prob"] == pytest.approx(0.82)
    assert topped["entry_price"] == pytest.approx(0.455)
    assert topped["shares"] == 20

    live = AdminStore(book).journal("live", NOW)
    assert [row["token_id"] for row in live["trades"]] == ["tok-live"]
    assert live["calibration"]["totals"]["trades"] == 0


def test_orders_filter_and_facets(book: psycopg.Connection[Any]) -> None:
    store = AdminStore(book)
    payload = store.orders("paper", NOW, city="Chicago", action="BUY")
    assert {row["token_id"] for row in payload["orders"]} == {"tok-a", "tok-b", "tok-c", "tok-x"}
    assert payload["facets"]["cities"] == {"Chicago": 5, "Denver": 1}
    assert payload["facets"]["statuses"] == {"filled": 5, "rejected": 1}
    assert store.orders("paper", NOW, status="rejected")["orders"][0]["notional"] is None
    assert len(store.orders("paper", NOW, limit=2)["orders"]) == 2


def test_performance_aggregates_trades(book: psycopg.Connection[Any]) -> None:
    payload = AdminStore(book).performance("paper", NOW)
    totals = payload["totals"]
    assert totals["trades"] == 2
    assert totals["win_rate"] == 0.5
    assert totals["realized_pnl"] == pytest.approx(-2.5)
    assert totals["invested"] == pytest.approx(8.1)
    assert totals["avg_roi"] == pytest.approx((1.5 / 4.1 - 1.0) / 2)
    assert totals["max_drawdown"] == pytest.approx(-6)
    assert totals["max_drawdown_pct"] == pytest.approx(-6 / 104)
    assert totals["fees"] == pytest.approx(0.2)
    assert [(d["day"], d["pnl"], d["realized_pnl"]) for d in payload["daily"]] == [
        (date(2031, 3, 9), pytest.approx(4), pytest.approx(-4.0)),
        (date(2031, 3, 10), pytest.approx(-3), pytest.approx(1.5)),
    ]
    by_side = {row["side"]: row for row in payload["by_side"]}
    assert by_side["YES"]["realized_pnl"] == pytest.approx(1.5)
    assert by_side["YES"]["open"] == 1
    assert by_side["NO"]["losses"] == 1
    assert [row["city"] for row in payload["by_city"]] == ["Chicago", "Denver"]


def test_system_reports_cycles_config_and_metar(book: psycopg.Connection[Any]) -> None:
    payload = AdminStore(book).system("paper", NOW)
    assert len(payload["cycles"]) == 4
    assert payload["cycles"][0]["duration_s"] == pytest.approx(4)
    assert payload["config"] == {
        "edge_min": 0.05,
        "max_open_tail": 0.04,
        "strategy": "consensus",
    }
    assert payload["cycles"][0]["strategy"] == "consensus"
    assert payload["cycles"][1]["strategy"] is None
    assert payload["stats_24h"]["cycles"] == 3
    assert payload["stats_24h"]["error_cycles"] == 1
    (metar,) = payload["metar"]
    assert metar["icao"] == "ZTST"
    assert metar["age_s"] == pytest.approx(3600)
    assert metar["tone"] == "ok"
