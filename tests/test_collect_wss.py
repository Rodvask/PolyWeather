"""Tests for WSS discovery, book tracking, and collection helpers."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from collections.abc import Callable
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


def test_discovery_tracks_only_the_city_local_date() -> None:
    events = (
        _event("highest-temperature-in-los-angeles-on-november-9-2026"),
        _event("highest-temperature-in-los-angeles-on-november-10-2026"),
        _event("highest-temperature-in-los-angeles-on-november-11-2026"),
        _event("highest-temperature-in-london-on-november-11-2026"),
        _event("lowest-temperature-in-los-angeles-on-november-10-2026"),
    )

    # 00:30 UTC is still 16:30 on November 10 in Los Angeles (PST) but already
    # November 11 in London: each city keeps its own local date, highest only.
    selected = _tracked_events(
        events,
        now=datetime(2026, 11, 11, 0, 30, tzinfo=UTC),
    )
    assert sorted(event.slug for event in selected) == [
        "highest-temperature-in-london-on-november-11-2026",
        "highest-temperature-in-los-angeles-on-november-10-2026",
    ]

    # After local midnight only the new day's ladder is tracked.
    selected = _tracked_events(
        events,
        now=datetime(2026, 11, 11, 8, 30, tzinfo=UTC),
    )
    assert sorted(event.slug for event in selected) == [
        "highest-temperature-in-london-on-november-11-2026",
        "highest-temperature-in-los-angeles-on-november-11-2026",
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
        rediscover_minutes=60.0,
        dry_run=False,
    )


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    """Await ``predicate`` without a fixed sleep, failing the test on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before the test deadline")
        await asyncio.sleep(0.005)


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


class _FailingRecorder(_Recorder):
    """Recorder that fails the next enqueue of one kind, like a writer error."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_next: str | None = None

    def _maybe_fail(self, kind: str) -> None:
        if self.fail_next == kind:
            self.fail_next = None
            raise RuntimeError(f"writer failed to enqueue {kind}")

    def enqueue_quote(self, record: QuoteTickRecord) -> None:
        self._maybe_fail("quote")
        super().enqueue_quote(record)

    def enqueue_trade(self, record: TradeTickRecord) -> None:
        self._maybe_fail("trade")
        super().enqueue_trade(record)

    def enqueue_book_update(self, record: WssBookUpdateRecord) -> None:
        self._maybe_fail("book")
        super().enqueue_book_update(record)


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


def test_cli_default_rediscover_minutes_is_hourly(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, float] = {}

    async def fake_run(args: argparse.Namespace) -> int:
        seen["minutes"] = args.rediscover_minutes
        return 0

    monkeypatch.setattr(collect_wss, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["collect_wss.py"])

    assert collect_wss.main() == 0
    assert seen["minutes"] == 60.0


def test_cli_rejects_non_positive_rediscover_minutes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", ["collect_wss.py", "--rediscover-minutes", "0"])

    with pytest.raises(SystemExit) as excinfo:
        collect_wss.main()

    assert excinfo.value.code == 2
    assert "--rediscover-minutes must be positive" in capsys.readouterr().err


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


# --- timer flush and handler failures ---------------------------------------


def test_timer_flush_stores_a_quiet_tokens_pending_quote_with_its_venue_time() -> None:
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

    # Inside the quote interval the pending top stays pending.
    assert cache.flush_pending(now=T0 + timedelta(seconds=5)) == 0
    assert len(recorder.quotes) == 1

    # No message arrives for the token; the timer flush stores the state.
    quiet_at = T0 + timedelta(seconds=12)
    assert cache.flush_pending(now=quiet_at) == 1

    assert len(recorder.quotes) == 2
    quote = recorder.quotes[1]
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quote.observed_at == changed_at
    assert quote.received_at == quiet_at

    # The stored state is no longer pending.
    assert cache.flush_pending(now=T0 + timedelta(seconds=40)) == 0
    assert len(recorder.quotes) == 2


def test_timer_flush_stores_a_pending_snapshot_with_its_venue_time() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    changed_at = T0 + timedelta(seconds=30)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(changed_at.timestamp() * 1000)),
        ),
        received_at=changed_at,
    )
    assert len(recorder.book_updates) == 1

    quiet_at = T0 + timedelta(seconds=61)
    assert cache.flush_pending(now=quiet_at) == 1

    assert len(recorder.book_updates) == 2
    snapshot = recorder.book_updates[1]
    assert snapshot.is_snapshot is True
    assert snapshot.observed_at == changed_at
    assert snapshot.received_at == quiet_at
    assert ("BUY", "0.10", "5") in [
        (level.side, level.price, level.size) for level in snapshot.levels
    ]

    assert cache.flush_pending(now=T0 + timedelta(seconds=200)) == 0
    assert len(recorder.book_updates) == 2


def test_timer_flush_writes_nothing_without_pending_state() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)

    assert cache.flush_pending(now=T0) == 0

    cache.handle(_book_message(), received_at=T0)

    assert cache.flush_pending(now=T0 + timedelta(seconds=120)) == 0
    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1


def test_forgetting_a_book_keeps_a_pending_quote_and_drops_the_snapshot() -> None:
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
    # A pending top of book and a changed book are waiting for the timer.
    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1

    # A malformed book resets the token: the reset book's levels were never
    # observed, so no timer flush may derive a snapshot from them.
    forgotten_at = T0 + timedelta(seconds=5)
    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=forgotten_at,
    )

    assert cache.flush_pending(now=T0 + timedelta(seconds=6), force=True) == 0
    # The pending top of book was observed by a message that succeeded, so it
    # is stored at its own venue time instead of being dropped with the book.
    assert [(quote.bid_price, quote.bid_size) for quote in recorder.quotes] == [
        (Decimal("0.09"), Decimal("163939.58")),
        (Decimal("0.10"), Decimal("5")),
    ]
    assert recorder.quotes[1].observed_at == changed_at
    assert recorder.quotes[1].received_at == forgotten_at
    assert len(recorder.book_updates) == 1


def test_forgotten_book_is_re_requested_at_most_once_per_interval() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0 + timedelta(seconds=1),
    )

    # The venue only resends a book on a new subscription, so a forgotten book
    # would stay dark until the next reconnect unless the open connection asks
    # for a fresh one.
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=2)) == ["yes-token"]

    # A token that keeps failing is asked for at most once per interval.
    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0 + timedelta(seconds=3),
    )
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=20)) == []
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=32)) == ["yes-token"]

    # A fresh book ends the re-requests: the token observed its book again.
    cache.handle(_book_message(), received_at=T0 + timedelta(seconds=40))
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=100)) == []


def test_reconnect_drops_queued_book_requests() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0 + timedelta(seconds=1),
    )
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=2)) == ["yes-token"]

    # The reconnect resubscribes everything, so the venue resends every book
    # and a queued re-request must not suppress one on the new socket.
    cache.start_connection(
        {"0xmarket-yes-token.POLYMARKET": "yes-token"},
        {"yes-token": "market-1"},
    )

    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=3)) == []


def test_subscription_update_drops_queued_book_requests_of_removed_tokens() -> None:
    recorder = _Recorder()
    cache = collect_wss.BookCache(recorder, snapshot_seconds=60.0, quote_seconds=10.0)
    cache.start_connection(
        {
            "0xmarket-yes-token.POLYMARKET": "yes-token",
            "0xmarket2-no-token.POLYMARKET": "no-token",
        },
        {"yes-token": "market-1", "no-token": "market-2"},
    )
    cache.handle(_book_message(), received_at=T0)
    cache.handle(_book_message() | {"asset_id": "no-token"}, received_at=T0)
    for token_id in ("yes-token", "no-token"):
        cache.handle(
            _book_message() | {"asset_id": token_id, "bids": "oops"},
            received_at=T0 + timedelta(seconds=1),
        )
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=2)) == [
        "no-token",
        "yes-token",
    ]

    # A removed token is unsubscribed by the caller: re-requesting its book
    # would subscribe the dropped token again.
    added, removed = cache.update_subscriptions(
        {"0xmarket-yes-token.POLYMARKET": "yes-token"},
        {"yes-token": "market-1"},
    )

    assert (added, removed) == ([], ["no-token"])
    assert cache.take_refetch_tokens(now=T0 + timedelta(seconds=40)) == ["yes-token"]


def test_subscription_update_keeps_its_token_lists_when_the_flush_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _FailingRecorder()
    cache = collect_wss.BookCache(recorder, snapshot_seconds=60.0, quote_seconds=10.0)
    cache.start_connection(
        {
            "0xmarket-yes-token.POLYMARKET": "yes-token",
            "0xmarket2-no-token.POLYMARKET": "no-token",
        },
        {"yes-token": "market-1", "no-token": "market-2"},
    )
    cache.handle(_book_message(), received_at=T0)
    cache.handle(_book_message() | {"asset_id": "no-token"}, received_at=T0)
    changed_at = T0 + timedelta(seconds=2)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            token_id="no-token",
            timestamp=str(int(changed_at.timestamp() * 1000)),
        ),
        received_at=changed_at,
    )

    # The removed token's last observed state cannot be stored: the writer
    # fails on the forced flush. The caller still needs its delta, otherwise
    # the tracked tokens and the live subscription set drift apart.
    recorder.fail_next = "quote"
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        added, removed = cache.update_subscriptions(
            {
                "0xmarket-yes-token.POLYMARKET": "yes-token",
                "0xmarket3-added-token.POLYMARKET": "added-token",
            },
            {"yes-token": "market-1", "added-token": "market-3"},
        )

    assert (added, removed) == (["added-token"], ["no-token"])
    assert "failed to flush the state of removed tokens" in caplog.text

    # The token set was updated anyway: the added token is tracked and the
    # removed one is dropped.
    cache.handle(_book_message() | {"asset_id": "added-token"}, received_at=changed_at)
    cache.handle(_book_message() | {"asset_id": "no-token"}, received_at=changed_at)
    assert [quote.token_id for quote in recorder.quotes] == [
        "yes-token",
        "no-token",
        "added-token",
    ]


def test_pending_top_from_the_failing_message_is_not_stored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _FailingRecorder()
    cache = _cache(recorder, snapshot_seconds=1.0)
    cache.handle(_book_message(), received_at=T0)

    # The price change applies its level, then its snapshot fails: the top it
    # left pending was read from a book that may be half applied, so storing it
    # would publish a state the venue never sent.
    recorder.fail_next = "book"
    failing_at = T0 + timedelta(seconds=2)
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        cache.handle(
            _price_change(
                price="0.10",
                size="5",
                timestamp=str(int(failing_at.timestamp() * 1000)),
            ),
            received_at=failing_at,
        )

    assert cache.handler_errors == {"price_change": 1}
    assert [(quote.bid_price, quote.bid_size) for quote in recorder.quotes] == [
        (Decimal("0.09"), Decimal("163939.58"))
    ]
    assert cache.flush_pending(now=failing_at + timedelta(seconds=30), force=True) == 0
    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1


def test_pending_top_from_a_prior_message_survives_a_failing_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _FailingRecorder()
    cache = _cache(recorder, snapshot_seconds=1.0)
    cache.handle(_book_message(), received_at=T0)
    observed_at = T0 + timedelta(seconds=2)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(observed_at.timestamp() * 1000)),
        ),
        received_at=observed_at,
    )
    # Inside the quote interval: the top of book waits for the timer.
    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 2

    # The next message moves the top again and then fails, so only the top the
    # successful message observed may be stored.
    recorder.fail_next = "book"
    failing_at = observed_at + timedelta(seconds=1)
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        cache.handle(
            _price_change(
                price="0.11",
                size="7",
                timestamp=str(int(failing_at.timestamp() * 1000)),
            ),
            received_at=failing_at,
        )

    assert cache.handler_errors == {"price_change": 1}
    assert [(quote.bid_price, quote.bid_size) for quote in recorder.quotes] == [
        (Decimal("0.09"), Decimal("163939.58")),
        (Decimal("0.10"), Decimal("5")),
    ]
    assert recorder.quotes[1].observed_at == observed_at
    assert recorder.quotes[1].received_at == failing_at


def test_failing_message_stores_a_repeated_token_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _FailingRecorder()
    cache = _cache(recorder, snapshot_seconds=1.0)
    cache.handle(_book_message(), received_at=T0)
    observed_at = T0 + timedelta(seconds=2)
    cache.handle(_price_change(price="0.10", size="5"), received_at=observed_at)

    # The venue can name one asset twice: its prior top is stored once.
    failing_at = observed_at + timedelta(seconds=1)
    changes = _price_change(price="0.11", size="7")["price_changes"]
    recorder.fail_next = "book"
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        cache.handle(
            _price_change(price="0.11", size="7") | {"price_changes": changes * 2},
            received_at=failing_at,
        )

    assert cache.handler_errors == {"price_change": 1}
    assert [(quote.bid_price, quote.bid_size) for quote in recorder.quotes] == [
        (Decimal("0.09"), Decimal("163939.58")),
        (Decimal("0.10"), Decimal("5")),
    ]


class _UnhashableEventType(str):
    """A decoded event type that cannot be hashed, like a list or a dict."""

    __hash__ = None  # type: ignore[assignment]


def test_unhashable_event_type_cannot_break_the_stream() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    # A book-mutating message fails after its event type was read from the
    # wire: deciding whether the book may be half-applied must not hash that
    # value, or the failure escapes the handler and ends the stream.
    cache.handle(
        _book_message()
        | {
            "event_type": _UnhashableEventType("book"),
            "bids": "oops",
        },
        received_at=T0 + timedelta(seconds=1),
    )

    assert cache.handler_errors == {"book": 1}
    # The book was forgotten, not left half applied: price changes are ignored
    # until the venue sends a fresh book, and the stream keeps running.
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int((T0 + timedelta(seconds=20)).timestamp() * 1000)),
        ),
        received_at=T0 + timedelta(seconds=20),
    )
    assert len(recorder.book_updates) == 1
    cache.handle(_book_message(), received_at=T0 + timedelta(seconds=60))
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int((T0 + timedelta(seconds=61)).timestamp() * 1000)),
        ),
        received_at=T0 + timedelta(seconds=61),
    )
    assert len(recorder.book_updates) == 2


def test_subscription_update_flushes_only_the_removed_tokens() -> None:
    recorder = _Recorder()
    cache = collect_wss.BookCache(recorder, snapshot_seconds=60.0, quote_seconds=10.0)
    cache.start_connection(
        {
            "0xmarket-yes-token.POLYMARKET": "yes-token",
            "0xmarket2-no-token.POLYMARKET": "no-token",
        },
        {"yes-token": "market-1", "no-token": "market-2"},
    )
    cache.handle(_book_message(), received_at=T0)
    cache.handle(_book_message() | {"asset_id": "no-token"}, received_at=T0)
    changed_at = T0 + timedelta(seconds=2)
    for token_id in ("yes-token", "no-token"):
        cache.handle(
            _price_change(
                price="0.10",
                size="5",
                token_id=token_id,
                timestamp=str(int(changed_at.timestamp() * 1000)),
            ),
            received_at=changed_at,
        )
    assert [quote.token_id for quote in recorder.quotes] == ["yes-token", "no-token"]
    assert len(recorder.book_updates) == 2

    added, removed = cache.update_subscriptions(
        {"0xmarket-yes-token.POLYMARKET": "yes-token"},
        {"yes-token": "market-1"},
    )

    assert (added, removed) == ([], ["no-token"])
    # The removed token's last observed state is stored before it is dropped:
    # no further message for it will ever flush it.
    assert [quote.token_id for quote in recorder.quotes] == [
        "yes-token",
        "no-token",
        "no-token",
    ]
    dropped_quote = recorder.quotes[2]
    assert (dropped_quote.bid_price, dropped_quote.bid_size) == (Decimal("0.10"), Decimal("5"))
    assert dropped_quote.observed_at == changed_at
    assert [snapshot.token_id for snapshot in recorder.book_updates] == [
        "yes-token",
        "no-token",
        "no-token",
    ]
    dropped_snapshot = recorder.book_updates[2]
    assert dropped_snapshot.is_snapshot is True
    assert dropped_snapshot.observed_at == changed_at
    assert ("BUY", "0.10", "5") in [
        (level.side, level.price, level.size) for level in dropped_snapshot.levels
    ]

    # The kept token's throttles are untouched: its pending top waits for its
    # own quote interval instead of being forced out by the update.
    quiet_at = T0 + timedelta(seconds=12)
    assert cache.flush_pending(now=quiet_at) == 1
    assert [quote.token_id for quote in recorder.quotes] == [
        "yes-token",
        "no-token",
        "no-token",
        "yes-token",
    ]
    assert recorder.quotes[3].observed_at == changed_at


def test_periodic_flush_logs_a_failure_and_keeps_flushing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    flushes: list[int] = []

    def flaky_flush(*, now: datetime, force: bool = False) -> int:
        del now, force
        flushes.append(1)
        if len(flushes) == 1:
            raise RuntimeError("flush exploded")
        return 0

    monkeypatch.setattr(cache, "flush_pending", flaky_flush)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collect_wss._flush_periodically(cache, stop, interval=0.01))
        try:
            await _wait_until(lambda: len(flushes) >= 2)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        asyncio.run(scenario())

    assert len(flushes) >= 2
    assert "periodic flush failed" in caplog.text


def test_periodic_flush_task_stores_a_quiet_tokens_pending_state() -> None:
    recorder = _Recorder()
    cache = _cache(recorder, quote_seconds=0.02)
    cache.handle(_book_message(), received_at=T0)
    changed_at = T0 + timedelta(seconds=1)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(changed_at.timestamp() * 1000)),
        ),
        received_at=T0,
    )
    assert len(recorder.quotes) == 1

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collect_wss._flush_periodically(cache, stop, interval=0.01))
        try:
            await _wait_until(lambda: len(recorder.quotes) == 2)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    quote = recorder.quotes[1]
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quote.observed_at == changed_at


def test_non_tick_error_on_a_book_mutating_event_forgets_the_book(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _FailingRecorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    # The writer fails after the price level was applied to the book: part of
    # the message landed, so the book can no longer be trusted.
    recorder.fail_next = "quote"
    later = T0 + timedelta(seconds=11)
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        cache.handle(
            _price_change(
                price="0.10",
                size="5",
                timestamp=str(int(later.timestamp() * 1000)),
            ),
            received_at=later,
        )

    assert cache.handler_errors == {"price_change": 1}
    assert "failed to process market event price_change" in caplog.text

    # The forgotten book takes no more price changes and stores nothing: only
    # a fresh venue ``book`` recovers the token.
    cache.handle(
        _price_change(price="0.11", size="5"),
        received_at=later + timedelta(seconds=20),
    )
    assert len(recorder.quotes) == 1
    assert len(recorder.book_updates) == 1
    assert cache.flush_pending(now=later + timedelta(seconds=30), force=True) == 0
    assert len(recorder.book_updates) == 1

    cache.handle(_book_message(), received_at=later + timedelta(seconds=60))
    assert len(recorder.quotes) == 2
    assert len(recorder.book_updates) == 2


def test_non_tick_error_on_a_non_mutating_event_keeps_the_book(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _FailingRecorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    # A trade never mutates the book, so its failure cannot invalidate it.
    recorder.fail_next = "trade"
    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        cache.handle(_trade_message(), received_at=T0 + timedelta(seconds=1))

    assert cache.handler_errors == {"last_trade_price": 1}
    assert "failed to process market event last_trade_price" in caplog.text

    later = T0 + timedelta(seconds=11)
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int(later.timestamp() * 1000)),
        ),
        received_at=later,
    )

    assert len(recorder.quotes) == 2
    quote = recorder.quotes[1]
    assert (quote.bid_price, quote.bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quote.ask_price == Decimal("0.98")


def test_tick_error_resets_the_book_without_counting_a_handler_failure() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)

    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0 + timedelta(seconds=1),
    )

    assert cache.handler_errors == {}

    # The reset book no longer accepts price changes; only a new book recovers it.
    cache.handle(
        _price_change(price="0.10", size="5"),
        received_at=T0 + timedelta(seconds=20),
    )

    assert len(recorder.quotes) == 1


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
        **_: object,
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
        **_: object,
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
        **_: object,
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
        **_: object,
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


def test_run_passes_the_rediscovery_interval_to_the_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, float] = {}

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
        *,
        rediscover_seconds: float,
    ) -> None:
        del url, cache, token_ids
        seen["rediscover_seconds"] = rediscover_seconds
        await stop.wait()

    monkeypatch.setattr(collect_wss, "TickWriter", _SilentWriter)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)
    args = _args(seconds=0.05)
    args.rediscover_minutes = 1.0

    assert asyncio.run(collect_wss.run(args)) == 0

    assert seen["rediscover_seconds"] == 60.0


def test_run_flushes_pending_state_at_clean_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quotes: list[QuoteTickRecord] = []
    snapshots: list[WssBookUpdateRecord] = []

    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs

        def enqueue_quote(self, record: QuoteTickRecord) -> None:
            quotes.append(record)

        def enqueue_trade(self, record: TradeTickRecord) -> None:
            del record

        def enqueue_book_update(self, record: WssBookUpdateRecord) -> None:
            snapshots.append(record)

        def close(self) -> None:
            return None

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    changed_at = T0 + timedelta(seconds=1)

    async def fake_stream(
        url: str,
        cache: collect_wss.BookCache,
        token_ids: list[str],
        stop: asyncio.Event,
        **_: object,
    ) -> None:
        del url, token_ids
        cache.handle(_book_message(), received_at=T0)
        # Inside the quote interval: nothing is stored while the collector runs.
        cache.handle(
            _price_change(
                price="0.10",
                size="5",
                timestamp=str(int(changed_at.timestamp() * 1000)),
            ),
            received_at=changed_at,
        )
        await stop.wait()

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)

    assert asyncio.run(collect_wss.run(_args(seconds=0.05))) == 0

    assert len(quotes) == 2
    assert (quotes[1].bid_price, quotes[1].bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quotes[1].observed_at == changed_at
    # The pending book change is stored at shutdown too, at its venue time.
    assert len(snapshots) == 2
    assert snapshots[1].observed_at == changed_at
    assert ("BUY", "0.10", "5") in [
        (level.side, level.price, level.size) for level in snapshots[1].levels
    ]


def test_shutdown_flushes_and_closes_the_writer_when_the_flusher_crashed(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    quotes: list[QuoteTickRecord] = []
    events: list[str] = []

    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs

        def enqueue_quote(self, record: QuoteTickRecord) -> None:
            quotes.append(record)

        def enqueue_trade(self, record: TradeTickRecord) -> None:
            del record

        def enqueue_book_update(self, record: WssBookUpdateRecord) -> None:
            del record

        def close(self) -> None:
            events.append("close")

    async def crashing_flusher(cache: object, stop: object, **_: object) -> None:
        del cache, stop
        raise RuntimeError("periodic flush crashed")

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    changed_at = T0 + timedelta(seconds=1)

    async def fake_stream(
        url: str,
        cache: collect_wss.BookCache,
        token_ids: list[str],
        stop: asyncio.Event,
        **_: object,
    ) -> None:
        del url, token_ids
        cache.handle(_book_message(), received_at=T0)
        # Inside the quote interval: the state is still pending at shutdown.
        cache.handle(
            _price_change(
                price="0.10",
                size="5",
                timestamp=str(int(changed_at.timestamp() * 1000)),
            ),
            received_at=changed_at,
        )
        await stop.wait()

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss, "_flush_periodically", crashing_flusher)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)

    with caplog.at_level(logging.ERROR, logger="polyweather.wss"):
        assert asyncio.run(collect_wss.run(_args(seconds=0.05))) == 0

    # A crashed flush task must not cost the queued rows their last store.
    assert len(quotes) == 2
    assert (quotes[1].bid_price, quotes[1].bid_size) == (Decimal("0.10"), Decimal("5"))
    assert quotes[1].observed_at == changed_at
    assert events == ["close"]
    assert "periodic flush task failed" in caplog.text


def test_shutdown_closes_the_writer_when_the_final_flush_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class _Writer:
        def __init__(self, dsn: str, **kwargs: object) -> None:
            del dsn, kwargs

        def enqueue_quote(self, record: QuoteTickRecord) -> None:
            del record

        def enqueue_trade(self, record: TradeTickRecord) -> None:
            del record

        def enqueue_book_update(self, record: WssBookUpdateRecord) -> None:
            del record

        def close(self) -> None:
            events.append("close")

    def failing_final_flush(_self: object, *, now: datetime, force: bool = False) -> int:
        del now
        if force:
            raise RuntimeError("final flush exploded")
        return 0

    async def fake_discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    async def fake_stream(
        url: str,
        cache: collect_wss.BookCache,
        token_ids: list[str],
        stop: asyncio.Event,
        **_: object,
    ) -> None:
        del url, cache, token_ids
        await stop.wait()

    monkeypatch.setattr(collect_wss, "TickWriter", _Writer)
    monkeypatch.setattr(collect_wss.BookCache, "flush_pending", failing_final_flush)
    monkeypatch.setattr(collect_wss, "_discover", fake_discover)
    monkeypatch.setattr(collect_wss, "_stream_until", fake_stream)

    # The final flush failing is reported, and the rows already queued still
    # reach Postgres because the writer is closed regardless.
    with pytest.raises(RuntimeError, match="final flush exploded"):
        asyncio.run(collect_wss.run(_args(seconds=0.05)))

    assert events == ["close"]


class _FakeSocket:
    """Stand-in for an open market connection that records sent frames."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, frame: str) -> None:
        self.sent.append(frame)


def test_rediscovery_updates_the_live_subscription_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    socket = _FakeSocket()
    answers: list[tuple[list[str], dict[str, str], dict[str, str | None]]] = [
        (
            ["slug"],
            {
                "0xmarket-yes-token.POLYMARKET": "yes-token",
                "0xmarket2-no-token.POLYMARKET": "no-token",
            },
            {"yes-token": "market-1", "no-token": "market-2"},
        ),
        (
            ["slug"],
            {"0xmarket2-no-token.POLYMARKET": "no-token"},
            {"no-token": "market-2"},
        ),
    ]
    calls: list[int] = []

    async def fake_discover_until_stopped(
        stop: asyncio.Event,
    ) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
        del stop
        index = min(len(calls), len(answers) - 1)
        calls.append(index)
        return answers[index]

    monkeypatch.setattr(collect_wss, "_discover_until_stopped", fake_discover_until_stopped)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._rediscover_into_socket(
                socket,
                cache,
                ["yes-token"],
                stop,
                interval=0.01,
            )
        )
        try:
            # The first update adds the new token and keeps the open one.
            await _wait_until(lambda: len(socket.sent) >= 1)
            # The existing book survived the update.
            cache.handle(
                _price_change(
                    price="0.10",
                    size="5",
                    timestamp=str(int((T0 + timedelta(seconds=30)).timestamp() * 1000)),
                ),
                received_at=T0 + timedelta(seconds=30),
            )
            # The added token is tracked.
            cache.handle(
                _book_message() | {"asset_id": "no-token"},
                received_at=T0 + timedelta(seconds=30),
            )
            # The second update drops the rolled-over token.
            await _wait_until(lambda: len(socket.sent) >= 2)
            cache.handle(
                _book_message(timestamp=str(int((T0 + timedelta(seconds=60)).timestamp() * 1000))),
                received_at=T0 + timedelta(seconds=60),
            )
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    assert [json.loads(frame) for frame in socket.sent] == [
        {"assets_ids": ["no-token"], "operation": "subscribe"},
        {"assets_ids": ["yes-token"], "operation": "unsubscribe"},
    ]

    # The existing book survived the subscription update.
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int((T0 + timedelta(seconds=30)).timestamp() * 1000)),
        ),
        received_at=T0 + timedelta(seconds=30),
    )
    # The added token is tracked, the removed token is not.
    cache.handle(
        _book_message() | {"asset_id": "no-token"},
        received_at=T0 + timedelta(seconds=30),
    )
    cache.handle(
        _book_message(timestamp=str(int((T0 + timedelta(seconds=60)).timestamp() * 1000))),
        received_at=T0 + timedelta(seconds=60),
    )

    assert [quote.token_id for quote in recorder.quotes] == [
        "yes-token",
        "yes-token",
        "no-token",
    ]
    assert recorder.quotes[1].bid_price == Decimal("0.10")


def test_rediscovery_with_an_unchanged_token_set_sends_no_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FakeSocket()
    calls: list[int] = []

    async def fake_discover_until_stopped(
        stop: asyncio.Event,
    ) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
        del stop
        calls.append(1)
        return (
            ["slug"],
            {"0xmarket-yes-token.POLYMARKET": "yes-token"},
            {"yes-token": "market-1"},
        )

    monkeypatch.setattr(collect_wss, "_discover_until_stopped", fake_discover_until_stopped)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._rediscover_into_socket(socket, cache, ["yes-token"], stop, interval=0.01)
        )
        try:
            await _wait_until(lambda: len(calls) >= 2)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    assert socket.sent == []


def test_rediscovery_failure_keeps_the_current_subscriptions(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    cache.handle(_book_message(), received_at=T0)
    socket = _FakeSocket()
    calls: list[int] = []

    async def fake_discover_until_stopped(
        stop: asyncio.Event,
    ) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
        del stop
        calls.append(1)
        raise ConnectionError("gamma unavailable")

    monkeypatch.setattr(collect_wss, "_discover_until_stopped", fake_discover_until_stopped)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._rediscover_into_socket(socket, cache, ["yes-token"], stop, interval=0.01)
        )
        try:
            await _wait_until(lambda: len(calls) >= 2)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        asyncio.run(scenario())

    assert socket.sent == []
    assert "periodic rediscovery failed" in caplog.text
    # The kept subscription is still tracked: its book applies price changes.
    cache.handle(
        _price_change(
            price="0.10",
            size="5",
            timestamp=str(int((T0 + timedelta(seconds=30)).timestamp() * 1000)),
        ),
        received_at=T0 + timedelta(seconds=30),
    )
    assert len(recorder.quotes) == 2


def test_rediscovery_keeps_subscriptions_when_no_markets_are_found(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FakeSocket()
    calls: list[int] = []

    async def fake_discover_until_stopped(
        stop: asyncio.Event,
    ) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
        del stop
        calls.append(1)
        return ([], {}, {})

    monkeypatch.setattr(collect_wss, "_discover_until_stopped", fake_discover_until_stopped)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._rediscover_into_socket(socket, cache, ["yes-token"], stop, interval=0.01)
        )
        try:
            await _wait_until(lambda: len(calls) >= 1)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        asyncio.run(scenario())

    assert socket.sent == []
    assert "periodic rediscovery found no markets" in caplog.text


def test_rediscovery_loop_stops_while_waiting_for_the_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FakeSocket()
    calls: list[int] = []

    async def fake_discover_until_stopped(
        stop: asyncio.Event,
    ) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
        del stop
        calls.append(1)
        return (["slug"], {}, {})

    monkeypatch.setattr(collect_wss, "_discover_until_stopped", fake_discover_until_stopped)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._rediscover_into_socket(socket, cache, ["yes-token"], stop, interval=60.0)
        )
        await asyncio.sleep(0.02)
        stop.set()
        await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    assert calls == []
    assert socket.sent == []


def test_rediscovery_returns_when_discovery_is_interrupted_by_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FakeSocket()

    async def fake_discover_until_stopped(
        stop: asyncio.Event,
    ) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
        del stop
        return None

    monkeypatch.setattr(collect_wss, "_discover_until_stopped", fake_discover_until_stopped)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._rediscover_into_socket(socket, cache, ["yes-token"], stop, interval=0.01)
        )
        await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    assert socket.sent == []


def test_connection_re_requests_a_forgotten_book_on_the_open_socket() -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FakeSocket()
    cache.handle(_book_message(), received_at=T0)
    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0 + timedelta(seconds=1),
    )

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._refetch_forgotten_books(socket, cache, stop, interval=0.01)
        )
        try:
            await _wait_until(lambda: len(socket.sent) >= 2)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    # A duplicate subscribe for an asset the venue already knows need not be
    # answered with a book, so the re-request leaves the subscription and joins
    # it again: the venue answers the added asset id with a fresh book.
    assert [json.loads(frame) for frame in socket.sent[:2]] == [
        {"assets_ids": ["yes-token"], "operation": "unsubscribe"},
        {"assets_ids": ["yes-token"], "operation": "subscribe"},
    ]


def test_book_re_request_survives_a_send_failure(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FlakySendSocket()
    cache.handle(_book_message(), received_at=T0)
    cache.handle(
        _book_message() | {"bids": [{"price": "oops", "size": "1"}]},
        received_at=T0 + timedelta(seconds=1),
    )
    # Shorten the re-request interval so the retry is observable in a test.
    monkeypatch.setattr(collect_wss, "REFETCH_INTERVAL_S", 0.02)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._refetch_forgotten_books(socket, cache, stop, interval=0.01)
        )
        try:
            await _wait_until(lambda: len(socket.sent) >= 3)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        asyncio.run(scenario())

    operations = [json.loads(frame)["operation"] for frame in socket.sent]
    # The failed subscribe neither ends the loop nor loses the token: the next
    # interval re-requests it from the beginning.
    assert operations[:3] == ["unsubscribe", "unsubscribe", "subscribe"]
    assert "book re-request failed" in caplog.text


def test_connection_sends_no_book_re_request_when_nothing_was_forgotten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    cache = _cache(recorder)
    socket = _FakeSocket()
    cache.handle(_book_message(), received_at=T0)
    polls: list[int] = []
    take = cache.take_refetch_tokens

    def counting_take(*, now: datetime) -> list[str]:
        polls.append(1)
        return take(now=now)

    monkeypatch.setattr(cache, "take_refetch_tokens", counting_take)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            collect_wss._refetch_forgotten_books(socket, cache, stop, interval=0.01)
        )
        try:
            await _wait_until(lambda: len(polls) >= 2)
        finally:
            stop.set()
            await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())

    assert socket.sent == []


class _FlakySendSocket(_FakeSocket):
    """Socket whose first ``subscribe`` frame fails, like a transient send error."""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    async def send(self, frame: str) -> None:
        if json.loads(frame)["operation"] == "subscribe" and not self.failed:
            self.failed = True
            raise RuntimeError("send failed")
        self.sent.append(frame)


class _FakeConnection:
    """Async context manager standing in for ``websockets.asyncio.client.connect``."""

    def __init__(self, websocket: _FakeSocket) -> None:
        self._websocket = websocket

    async def __aenter__(self) -> _FakeSocket:
        return self._websocket

    async def __aexit__(self, *exc: object) -> None:
        return None


def test_connection_background_task_failure_is_logged(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    socket = _FakeSocket()

    async def failing_heartbeat(websocket: object, interval: float = 10.0) -> None:
        del websocket, interval
        raise ConnectionError("heartbeat send failed")

    async def quiet_rediscovery(*args: object, **kwargs: object) -> None:
        del args, kwargs
        await asyncio.sleep(3600)

    async def closed_stream(websocket: object, cache: object) -> None:
        del websocket, cache
        await asyncio.sleep(0.01)

    monkeypatch.setattr(collect_wss, "connect", lambda *args, **kwargs: _FakeConnection(socket))
    monkeypatch.setattr(collect_wss, "_heartbeat", failing_heartbeat)
    monkeypatch.setattr(collect_wss, "_rediscover_into_socket", quiet_rediscovery)
    monkeypatch.setattr(collect_wss, "_read_messages", closed_stream)

    with caplog.at_level(logging.WARNING, logger="polyweather.wss"):
        asyncio.run(
            collect_wss._run_connection(
                "wss://example.test/market",
                _cache(_Recorder()),
                ["yes-token"],
                asyncio.Event(),
                rediscover_seconds=60.0,
            )
        )

    # A dead background task is reported instead of being swallowed, and only
    # the failure is: cancelling one on connection close is not an error.
    assert "background task heartbeat failed" in caplog.text
    assert "heartbeat send failed" in caplog.text
    assert caplog.text.count("background task") == 1


def test_connection_runs_the_book_re_request_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    socket = _FakeSocket()
    started: list[str] = []

    async def recording_refetch(
        websocket: object,
        cache: object,
        stop: object,
        **kwargs: object,
    ) -> None:
        del websocket, cache, stop, kwargs
        started.append("refetch")
        await asyncio.sleep(3600)

    async def quiet_task(*args: object, **kwargs: object) -> None:
        del args, kwargs
        await asyncio.sleep(3600)

    async def closed_stream(websocket: object, cache: object) -> None:
        del websocket, cache
        await asyncio.sleep(0.01)

    monkeypatch.setattr(collect_wss, "connect", lambda *args, **kwargs: _FakeConnection(socket))
    monkeypatch.setattr(collect_wss, "_refetch_forgotten_books", recording_refetch)
    monkeypatch.setattr(collect_wss, "_heartbeat", quiet_task)
    monkeypatch.setattr(collect_wss, "_rediscover_into_socket", quiet_task)
    monkeypatch.setattr(collect_wss, "_read_messages", closed_stream)

    asyncio.run(
        collect_wss._run_connection(
            "wss://example.test/market",
            _cache(_Recorder()),
            ["yes-token"],
            asyncio.Event(),
            rediscover_seconds=60.0,
        )
    )

    # A forgotten book is only recovered if the open connection runs the
    # re-request loop.
    assert started == ["refetch"]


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
