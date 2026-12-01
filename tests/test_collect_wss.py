"""Tests for WSS discovery, book tracking, and collection helpers."""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from polyweather.data.gamma import GammaEvent, parse_gamma_event
from polyweather.data.wss import snapshot_sequence
from polyweather.domain.models import QuoteTickRecord, TradeTickRecord, WssBookUpdateRecord
from scripts import collect_wss
from scripts.collect_wss import _tracked_events

T0 = datetime(2026, 6, 29, 17, 15, 57, 257000, tzinfo=UTC)
INSTRUMENT_ID = "0xmarket-yes-token.POLYMARKET"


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


# --- raw market-channel messages -------------------------------------------


def _book_message(*, timestamp: str | None = None) -> dict[str, object]:
    return {
        "event_type": "book",
        "market": "0xmarket",
        "asset_id": "yes-token",
        "timestamp": timestamp or str(int(T0.timestamp() * 1000)),
        "hash": "0xabc123",
        "bids": [
            {"price": "0.08", "size": "33343.4"},
            {"price": "0.09", "size": "163939.58"},
        ],
        "asks": [
            {"price": "0.99", "size": "218442.27"},
            {"price": "0.98", "size": "13229.55"},
        ],
    }


def _price_change(
    *,
    price: str,
    size: str,
    side: str = "BUY",
    token_id: str = "yes-token",
    timestamp: str | None = None,
) -> dict[str, object]:
    return {
        "event_type": "price_change",
        "market": "0xmarket",
        "timestamp": timestamp or str(int(T0.timestamp() * 1000)),
        "price_changes": [
            {
                "asset_id": token_id,
                "price": price,
                "size": size,
                "side": side,
                "best_bid": price,
                "best_ask": price,
            }
        ],
    }


def _trade_message() -> dict[str, object]:
    return {
        "event_type": "last_trade_price",
        "market": "0xmarket",
        "asset_id": "yes-token",
        "price": "0.08",
        "size": "219.217767",
        "fee_rate_bps": "0",
        "side": "SELL",
        "timestamp": str(int(T0.timestamp() * 1000)),
        "transaction_hash": "0xeeefff",
    }


def _args(*, seconds: float) -> argparse.Namespace:
    return argparse.Namespace(
        dsn="postgresql://unused/test",
        seconds=seconds,
        snapshot_seconds=60.0,
        quote_seconds=10.0,
        dry_run=False,
    )


class _Recorder:
    def __init__(self) -> None:
        self.quotes: list[QuoteTickRecord] = []
        self.trades: list[TradeTickRecord] = []
        self.book_updates: list[WssBookUpdateRecord] = []

    def enqueue_quote(self, record: QuoteTickRecord) -> None:
        self.quotes.append(record)

    def enqueue_trade(self, record: TradeTickRecord) -> None:
        self.trades.append(record)

    def enqueue_book_update(self, record: WssBookUpdateRecord) -> None:
        self.book_updates.append(record)


def _cache(
    recorder: _Recorder,
    *,
    snapshot_seconds: float = 60.0,
    quote_seconds: float = 10.0,
) -> collect_wss.BookCache:
    cache = collect_wss.BookCache(
        recorder,
        snapshot_seconds=snapshot_seconds,
        quote_seconds=quote_seconds,
    )
    cache.start_connection(
        {"0xmarket-yes-token.POLYMARKET": "yes-token"},
        {"yes-token": "market-1"},
    )
    return cache


def test_first_book_writes_quote_and_snapshot() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    received_at = T0 + timedelta(milliseconds=255)

    cache.handle(_book_message(), received_at=received_at)

    assert len(recorder.quotes) == 1
    quote = recorder.quotes[0]
    assert quote.token_id == "yes-token"
    assert quote.instrument_id == INSTRUMENT_ID
    assert quote.market_id == "market-1"
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.09"), Decimal("163939.58"))
    assert (quote.ask_price, quote.ask_size) == (Decimal("0.98"), Decimal("13229.55"))
    assert quote.received_at == received_at

    assert len(recorder.book_updates) == 1
    snapshot = recorder.book_updates[0]
    assert snapshot.is_snapshot is True
    assert snapshot.token_id == "yes-token"
    assert snapshot.sequence == snapshot_sequence(T0)
    assert [(level.side, level.price, level.size) for level in snapshot.levels] == [
        ("BUY", "0.08", "33343.4"),
        ("BUY", "0.09", "163939.58"),
        ("SELL", "0.98", "13229.55"),
        ("SELL", "0.99", "218442.27"),
    ]


def test_snapshot_throttled_within_interval_but_quotes_continue() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    cache.handle(
        _price_change(price="0.10", size="5"),
        received_at=T0 + timedelta(seconds=30),
    )

    assert len(recorder.book_updates) == 1
    assert [quote.bid_price for quote in recorder.quotes] == [
        Decimal("0.09"),
        Decimal("0.10"),
    ]


def test_snapshot_written_after_interval_when_book_changed() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    changed_at = T0 + timedelta(seconds=61)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(changed_at.timestamp() * 1000)),
        ),
        received_at=changed_at,
    )

    assert len(recorder.book_updates) == 2
    latest = recorder.book_updates[1]
    assert latest.is_snapshot is True
    assert latest.observed_at == changed_at
    assert latest.received_at == changed_at
    assert latest.sequence != recorder.book_updates[0].sequence
    assert ("BUY", "0.10", "5") in [
        (level.side, level.price, level.size) for level in latest.levels
    ]


def test_snapshot_skipped_after_interval_when_book_unchanged() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    cache.handle(
        _price_change(price="0.08", size="33343.4"),
        received_at=T0 + timedelta(seconds=120),
    )

    assert len(recorder.book_updates) == 1
    assert len(recorder.quotes) == 1


def test_first_quote_of_a_connection_emits_immediately() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    cache.handle(_book_message(), received_at=T0)

    assert [quote.bid_price for quote in recorder.quotes] == [Decimal("0.09")]

    # A reconnect resets the quote throttle: the first book of the new
    # connection is stored even inside the previous connection's interval.
    cache.start_connection(
        {"0xmarket-yes-token.POLYMARKET": "yes-token"},
        {"yes-token": "market-1"},
    )
    cache.handle(_book_message(), received_at=T0 + timedelta(seconds=1))

    assert [quote.bid_price for quote in recorder.quotes] == [
        Decimal("0.09"),
        Decimal("0.09"),
    ]


def test_no_second_quote_within_quote_interval() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    cache.handle(
        _price_change(price="0.10", size="5"),
        received_at=T0 + timedelta(seconds=9),
    )

    assert [quote.bid_price for quote in recorder.quotes] == [Decimal("0.09")]


def test_latest_top_emitted_after_quote_interval() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    cache.handle(
        _price_change(price="0.10", size="5"),
        received_at=T0 + timedelta(seconds=1),
    )

    latest_at = T0 + timedelta(seconds=20)
    cache.handle(
        _price_change(
            price="0.11",
            size="7",
            timestamp=str(int(latest_at.timestamp() * 1000)),
        ),
        received_at=latest_at,
    )

    assert len(recorder.quotes) == 2
    quote = recorder.quotes[1]
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.11"), Decimal("7"))
    assert quote.observed_at == latest_at
    assert quote.received_at == latest_at


def test_pending_top_emitted_on_next_message_with_its_own_venue_time() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    changed_at = T0 + timedelta(seconds=2)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(changed_at.timestamp() * 1000)),
        ),
        received_at=changed_at,
    )
    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1

    # The next message for this token need not change the top: the pending
    # state is still flushed, with the venue time it was observed at.
    flush_at = T0 + timedelta(seconds=12)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(flush_at.timestamp() * 1000)),
        ),
        received_at=flush_at,
    )

    assert len(recorder.quotes) == 2
    quote = recorder.quotes[1]
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quote.observed_at == changed_at
    assert quote.received_at == flush_at


def test_trade_message_flushes_a_pending_top_after_the_interval() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    changed_at = T0 + timedelta(seconds=2)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(changed_at.timestamp() * 1000)),
        ),
        received_at=changed_at,
    )
    assert len(recorder.quotes) == 1

    flush_at = T0 + timedelta(seconds=15)
    cache.handle(
        _trade_message() | {"timestamp": str(int(flush_at.timestamp() * 1000))},
        received_at=flush_at,
    )

    assert len(recorder.quotes) == 2
    quote = recorder.quotes[1]
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quote.observed_at == changed_at
    assert quote.received_at == flush_at


def test_unchanged_top_emits_nothing_after_quote_interval() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    cache.handle(
        _price_change(price="0.08", size="33343.4"),
        received_at=T0 + timedelta(seconds=30),
    )
    cache.handle(
        _price_change(price="0.09", size="163939.58"),
        received_at=T0 + timedelta(seconds=31),
    )

    assert len(recorder.quotes) == 1


def test_book_cache_rejects_non_positive_quote_seconds() -> None:
    with pytest.raises(ValueError, match="quote_seconds must be positive"):
        collect_wss.BookCache(_Recorder(), quote_seconds=0)


def test_cli_rejects_non_positive_quote_seconds(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", ["collect_wss.py", "--quote-seconds", "0"])

    with pytest.raises(SystemExit) as excinfo:
        collect_wss.main()

    assert excinfo.value.code == 2
    assert "--quote-seconds must be positive" in capsys.readouterr().err


def test_deeper_level_change_does_not_emit_quote_but_marks_book() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    cache.handle(
        _price_change(
            price="0.02",
            size="10",
            timestamp=str(int((T0 + timedelta(seconds=61)).timestamp() * 1000)),
        ),
        received_at=T0 + timedelta(seconds=61),
    )

    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 2


def test_price_change_before_book_snapshot_is_ignored() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    cache.handle(
        _price_change(price="0.10", size="5"),
        received_at=T0,
    )

    assert recorder.quotes == []
    assert recorder.book_updates == []


def test_reconnect_resets_book_until_next_snapshot() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    # A new connection starts without book state: price changes alone cannot
    # be applied to a book we have not received yet.
    cache.start_connection(
        {"0xmarket-yes-token.POLYMARKET": "yes-token"},
        {"yes-token": "market-1"},
    )
    cache.handle(
        _price_change(price="0.10", size="5"),
        received_at=T0 + timedelta(seconds=90),
    )
    assert len(recorder.quotes) == 1

    cache.handle(
        _book_message(timestamp=str(int((T0 + timedelta(seconds=90)).timestamp() * 1000))),
        received_at=T0 + timedelta(seconds=90),
    )
    assert len(recorder.quotes) == 2
    assert len(recorder.book_updates) == 2


def test_last_trade_price_emits_trade_tick() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    cache.handle(_trade_message(), received_at=T0 + timedelta(milliseconds=255))

    assert len(recorder.trades) == 1
    trade = recorder.trades[0]
    assert trade.token_id == "yes-token"
    assert trade.market_id == "market-1"
    assert (trade.price, trade.size) == (Decimal("0.08"), Decimal("219.217767"))
    assert trade.aggressor_side == "SELL"
    assert trade.exchange_trade_id == "0xeeefff"
    assert trade.received_at == T0 + timedelta(milliseconds=255)


def test_invalid_message_is_skipped_without_killing_the_stream() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0,
    )
    cache.handle(_book_message(), received_at=T0)

    assert len(recorder.book_updates) == 1
    assert len(recorder.quotes) == 1


def test_malformed_message_is_skipped_without_killing_the_stream(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    # Not a WssTickError: iterating a string where the venue sends a list.
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        cache.handle(
            {
                "event_type": "price_change",
                "timestamp": str(int(T0.timestamp() * 1000)),
                "price_changes": "oops",
            },
            received_at=T0,
        )

    cache.handle(_book_message(), received_at=T0)

    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1
    assert "failed to process market event price_change" in caplog.text


def test_failed_message_drops_the_half_applied_book_until_next_snapshot() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    bad = _price_change(price="0.10", size="5")
    bad["price_changes"].append({"asset_id": "yes-token", "price": "x", "size": "1", "side": "BUY"})

    cache.handle(bad, received_at=T0 + timedelta(seconds=30))
    cache.handle(_price_change(price="0.11", size="5"), received_at=T0 + timedelta(seconds=60))

    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1
    cache.handle(_book_message(), received_at=T0 + timedelta(seconds=90))
    assert len(recorder.book_updates) == 2


def test_unsupported_events_and_unknown_tokens_are_ignored() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    cache.handle({"event_type": "tick_size_change", "asset_id": "yes-token"}, received_at=T0)
    cache.handle({"event_type": "market_resolved", "asset_id": "yes-token"}, received_at=T0)
    cache.handle(
        _price_change(price="0.10", size="5", token_id="other-token"),
        received_at=T0,
    )
    cache.handle(_book_message() | {"asset_id": "other-token"}, received_at=T0)

    assert recorder.quotes == []
    assert recorder.book_updates == []


# --- Postgres batching writer ---------------------------------------------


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
        is_snapshot=True,
    )

    collect_wss.TickWriter._flush(store, [], [], [record])

    assert store.book_updates == [record]
    assert store.health == {"wss_book": "ok"}
    assert store.commits == 1


def test_backoff_is_capped_and_backs_off() -> None:
    delays = [collect_wss.backoff_delay(attempt) for attempt in range(8)]

    assert delays[0] < delays[3]
    assert max(delays) <= collect_wss.MAX_BACKOFF_S


def test_backoff_delay_survives_a_long_outage() -> None:
    # An outage of a thousand failed attempts must not overflow the exponent.
    delay = collect_wss.backoff_delay(10_000)

    assert 0 < delay <= collect_wss.MAX_BACKOFF_S


def test_run_rediscovers_and_resubscribes_after_a_dropped_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discoveries: list[str] = []
    events: list[object] = []

    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs
            events.append("writer")

        def close(self) -> None:
            events.append("close")

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        discoveries.append("discover")
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    async def fake_stream(
        url: str,
        cache: object,
        token_ids: list[str],
        stop: object,
    ) -> None:
        del url, cache, stop
        events.append(("stream", tuple(token_ids)))
        raise OSError("socket reset")

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)
    monkeypatch.setattr(collect_wss, "backoff_delay", lambda attempt: 0.01)
    args = _args(seconds=0.15)

    assert asyncio.run(collect_wss.run(args)) == 0

    assert len(discoveries) >= 2
    assert events[0] == "writer"
    assert events[-1] == "close"
    assert ("stream", ("yes-token",)) in events


def test_deadline_shutdown_is_not_reported_as_a_venue_close(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs

        def close(self) -> None:
            return None

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    async def fake_stream(
        url: str,
        cache: object,
        token_ids: list[str],
        stop: asyncio.Event,
    ) -> None:
        del url, cache, token_ids
        await stop.wait()

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        assert asyncio.run(collect_wss.run(_args(seconds=0.05))) == 0

    assert "market stream closed by the venue" not in caplog.text


def test_venue_close_is_still_reported(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs

        def close(self) -> None:
            return None

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    async def fake_stream(
        url: str,
        cache: object,
        token_ids: list[str],
        stop: asyncio.Event,
    ) -> None:
        del url, cache, token_ids, stop

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)
    monkeypatch.setattr(collect_wss, "backoff_delay", lambda attempt: 0.01)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        assert asyncio.run(collect_wss.run(_args(seconds=0.1))) == 0

    assert "market stream closed by the venue" in caplog.text


class _SilentWriter:
    def __init__(self, dsn: str, **kwargs: object) -> None:
        del dsn, kwargs

    def close(self) -> None:
        return None


def test_discovery_failure_keeps_the_last_known_subscription_set(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    discoveries: list[str] = []
    streams: list[tuple[str, ...]] = []

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        discoveries.append("discover")
        if len(discoveries) == 1:
            return (
                ["slug"],
                {"0xmarket-yes-token.POLYMARKET": "yes-token"},
                {"yes-token": "market-1"},
            )
        raise ConnectionError("gamma unavailable")

    async def fake_stream(
        url: str,
        cache: object,
        token_ids: list[str],
        stop: asyncio.Event,
    ) -> None:
        del url, cache
        streams.append(tuple(token_ids))
        if len(streams) == 1:
            raise OSError("socket reset")
        await stop.wait()

    monkeypatch.setattr(collect_wss, "TickWriter", _SilentWriter)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)
    monkeypatch.setattr(collect_wss, "backoff_delay", lambda attempt: 0.01)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        assert asyncio.run(collect_wss.run(_args(seconds=0.15))) == 0

    assert len(discoveries) >= 2
    # The failed rediscovery resubscribes to the set that was last known good.
    assert streams == [("yes-token",), ("yes-token",)]
    assert "discovery failed" in caplog.text
    assert "no active shortlisted v1/v2 markets found" not in caplog.text


def test_run_retries_when_discovery_never_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[str] = []

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        attempts.append("discover")
        raise ConnectionError("gamma down")

    async def fake_stream(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not stream without a discovered subscription set")

    monkeypatch.setattr(collect_wss, "TickWriter", _SilentWriter)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)
    monkeypatch.setattr(collect_wss, "backoff_delay", lambda attempt: 0.01)

    assert asyncio.run(collect_wss.run(_args(seconds=0.15))) == 0

    assert len(attempts) >= 2


def test_stop_interrupts_a_slow_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        attempts.append("discover")
        await asyncio.sleep(2.0)
        raise AssertionError("discovery must be interrupted by stop")

    monkeypatch.setattr(collect_wss, "TickWriter", _SilentWriter)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)

    started = time.monotonic()
    assert asyncio.run(collect_wss.run(_args(seconds=0.05))) == 0

    assert time.monotonic() - started < 1
    assert len(attempts) == 1


class _FakeWebSocket:
    """Minimal async-iterator stand-in for one market connection."""

    def __init__(
        self,
        frames: list[str],
        *,
        delay: float = 0.0,
        silent_after: bool = False,
    ) -> None:
        self._frames = list(frames)
        self._delay = delay
        self._silent_after = silent_after

    def __aiter__(self) -> _FakeWebSocket:
        return self

    async def __anext__(self) -> str:
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._frames:
            return self._frames.pop(0)
        if self._silent_after:
            await asyncio.sleep(3600)
        raise StopAsyncIteration


def test_silent_connection_is_closed_for_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collect_wss, "READ_IDLE_TIMEOUT_S", 0.05)
    websocket = _FakeWebSocket([], silent_after=True)

    with pytest.raises(ConnectionError, match="no market frame"):
        asyncio.run(
            asyncio.wait_for(
                collect_wss._read_messages(websocket, _cache(_Recorder())),
                5.0,
            )
        )


def test_inbound_frames_including_pong_reset_the_idle_timer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(collect_wss, "READ_IDLE_TIMEOUT_S", 0.2)
    # Three frames 0.1s apart outlive the idle timeout without any market data.
    websocket = _FakeWebSocket(["PONG", "PONG", "PONG"], delay=0.1)

    asyncio.run(
        asyncio.wait_for(
            collect_wss._read_messages(websocket, _cache(_Recorder())),
            5.0,
        )
    )


def test_run_exits_when_no_markets_are_discovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs

        def close(self) -> None:
            return None

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        return ([], {}, {})

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)

    assert asyncio.run(collect_wss.run(_args(seconds=0))) == 1
