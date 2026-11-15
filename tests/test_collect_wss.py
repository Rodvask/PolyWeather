"""Tests for WSS discovery and collection helpers."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from polyweather.data.gamma import GammaEvent, parse_gamma_event
from polyweather.domain.models import QuoteTickRecord, WssBookUpdateRecord
from scripts import collect_wss
from scripts.collect_wss import _tracked_events


def _event(slug: str, *, version: str = "v1") -> GammaEvent:
    market: dict[str, object] = {
        "id": f"{slug}-market",
        "question": "Will the highest temperature be 15°C or below?",
        "groupItemTitle": "15°C or below",
        "slug": f"{slug}-market",
        "conditionId": f"0x{slug}",
        "clobTokenIds": ["yes-token", "no-token"],
        "positionIds": ["position-yes", "position-no"],
        "outcomes": ["Yes", "No"],
        "outcomePrices": ["0.5", "0.5"],
        "version": version,
        "fees": {},
        "orderMinSize": "5",
        "orderPriceMinTickSize": "0.001",
        "negRisk": True,
        "acceptingOrders": True,
        "closed": False,
        "description": "Routine METAR observations.",
    }
    return parse_gamma_event(
        {
            "id": slug,
            "slug": slug,
            "title": slug,
            "active": True,
            "closed": False,
            "negRisk": True,
            "markets": [market],
        }
    )


def test_discovery_uses_city_local_date_after_utc_midnight() -> None:
    events = (
        _event("highest-temperature-in-los-angeles-on-november-9-2026"),
        _event("highest-temperature-in-los-angeles-on-november-10-2026"),
        _event("highest-temperature-in-los-angeles-on-november-11-2026"),
    )

    # 00:30 UTC is still 16:30 on November 10 in Los Angeles (PST).
    # Subscribe both the still-active event and the next one.
    selected = _tracked_events(
        events,
        now=datetime(2026, 11, 11, 0, 30, tzinfo=UTC),
    )
    assert [event.slug for event in selected] == [
        "highest-temperature-in-los-angeles-on-november-10-2026",
        "highest-temperature-in-los-angeles-on-november-11-2026",
    ]

    # At local midnight the previous event is no longer eligible.
    selected = _tracked_events(
        events,
        now=datetime(2026, 11, 11, 8, 30, tzinfo=UTC),
    )
    assert [event.slug for event in selected] == [
        "highest-temperature-in-los-angeles-on-november-11-2026"
    ]


def test_discovery_tracks_both_protocols_for_same_city_kind_date() -> None:
    events = (
        _event("highest-temperature-in-los-angeles-on-november-10-2026"),
        _event(
            "polyv2-highest-temperature-in-los-angeles-on-november-10-2026",
            version="v2",
        ),
    )
    selected = _tracked_events(
        events,
        now=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    )
    assert [event.slug for event in selected] == [
        "polyv2-highest-temperature-in-los-angeles-on-november-10-2026",
        "highest-temperature-in-los-angeles-on-november-10-2026",
    ]


def test_discovery_requires_aware_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _tracked_events((), now=datetime(2026, 11, 11, 0, 30))


class _FakeStore:
    def __init__(self) -> None:
        self.quotes: list[QuoteTickRecord] = []
        self.book_updates: list[WssBookUpdateRecord] = []
        self.health_status: str | None = None
        self.health: dict[str, str] = {}
        self.commits = 0

    def __enter__(self) -> _FakeStore:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def record_quote_ticks(self, records: list[QuoteTickRecord]) -> int:
        self.quotes.extend(records)
        return len(records)

    def record_trade_ticks(self, records: list[object]) -> int:
        return 0

    def record_wss_book_updates(self, records: list[WssBookUpdateRecord]) -> int:
        self.book_updates.extend(records)
        return len(records)

    def record_health(self, source: str, *, last_ts: object, status: str, lag_s: object) -> None:
        self.health_status = status
        self.health[source] = status

    def commit(self) -> None:
        self.commits += 1


def test_writer_retries_after_database_startup_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeStore()
    attempts: list[str] = []

    def factory(dsn: str) -> _FakeStore:
        attempts.append(dsn)
        if len(attempts) == 1:
            raise ConnectionError("database unavailable")
        return fake

    monkeypatch.setattr(collect_wss, "PostgresStore", factory)
    writer = collect_wss.TickWriter(
        "postgresql://unused/test",
        batch_size=1,
        flush_seconds=0.02,
        retry_seconds=0.02,
    )
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    writer.enqueue_quote(
        QuoteTickRecord(
            token_id="token-1",
            instrument_id="0xabc-token-1.POLYMARKET",
            market_id="market-1",
            bid_price=Decimal("0.48"),
            ask_price=Decimal("0.52"),
            bid_size=Decimal("10"),
            ask_size=Decimal("12"),
            observed_at=observed_at,
            received_at=observed_at,
        )
    )
    deadline = time.monotonic() + 2
    while not fake.quotes and time.monotonic() < deadline:
        time.sleep(0.01)
    writer.close()

    assert len(attempts) >= 2
    assert fake.quotes
    assert fake.health_status == "ok"


class _FailingStore(_FakeStore):
    def __init__(self) -> None:
        super().__init__()
        self.conn = self
        self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True

    def record_quote_ticks(self, records: list[QuoteTickRecord]) -> int:
        raise ConnectionError("database write failed")


def test_flush_keeps_batch_and_marks_error_on_failure() -> None:
    store = _FailingStore()
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    quote = QuoteTickRecord(
        token_id="token-1",
        instrument_id="0xabc-token-1.POLYMARKET",
        market_id="market-1",
        bid_price=Decimal("0.48"),
        ask_price=Decimal("0.52"),
        bid_size=Decimal("10"),
        ask_size=Decimal("12"),
        observed_at=observed_at,
        received_at=observed_at,
    )
    quotes = [quote]
    with pytest.raises(ConnectionError):
        collect_wss.TickWriter._flush(store, quotes, [], [])

    assert quotes == [quote]
    assert store.rolled_back
    assert store.health_status == "error"


def test_flush_records_book_update_and_health() -> None:
    store = _FakeStore()
    observed_at = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    received_at = datetime(2026, 11, 10, 12, 0, 1, tzinfo=UTC)
    record = WssBookUpdateRecord(
        token_id="token-1",
        instrument_id="0xabc-token-1.POLYMARKET",
        market_id="market-1",
        sequence=7,
        observed_at=observed_at,
        received_at=received_at,
    )

    collect_wss.TickWriter._flush(store, [], [], [record])

    assert store.book_updates == [record]
    assert store.health == {"wss_book": "ok"}
    assert store.commits == 1
