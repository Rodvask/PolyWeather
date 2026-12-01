"""Tests for raw CLOB market-stream normalization.

Fixtures are the documented wire messages from
https://docs.polymarket.com/market-data/realtime-data (market channel).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from polyweather.data.wss import (
    DEFAULT_SNAPSHOT_SECONDS,
    MARKET_WS_URL,
    PING_INTERVAL_S,
    WssTickError,
    book_levels_from_message,
    book_snapshot_record,
    decode_messages,
    instrument_id_for_market,
    millis_to_datetime,
    price_change_levels,
    quote_record_from_top,
    snapshot_sequence,
    subscription_frame,
    trade_record_from_message,
)

VENUE_TS = datetime(2026, 6, 29, 17, 15, 57, 257000, tzinfo=UTC)
RECEIVED_AT = datetime(2026, 6, 29, 17, 15, 57, 512000, tzinfo=UTC)

BOOK = {
    "event_type": "book",
    "market": "0x747dc809fb79e1b05be09c42d6179459a58de2ef3e40f02484a4e1260f741f75",
    "asset_id": "yes-token",
    "timestamp": "1782753357257",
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

PRICE_CHANGE = {
    "event_type": "price_change",
    "market": "0x747dc809fb79e1b05be09c42d6179459a58de2ef3e40f02484a4e1260f741f75",
    "price_changes": [
        {
            "asset_id": "yes-token",
            "price": "0.08",
            "size": "33343.4",
            "side": "BUY",
            "hash": "56621a121a47ed9333273e21c83b660cff37ae50",
            "best_bid": "0.08",
            "best_ask": "0.09",
        }
    ],
    "timestamp": "1782753357257",
}

LAST_TRADE = {
    "event_type": "last_trade_price",
    "market": "0x747dc809fb79e1b05be09c42d6179459a58de2ef3e40f02484a4e1260f741f75",
    "asset_id": "yes-token",
    "price": "0.08",
    "size": "219.217767",
    "fee_rate_bps": "0",
    "side": "SELL",
    "timestamp": "1782753357257",
    "transaction_hash": "0xeeefff",
}


def test_market_endpoint_and_cadence_constants() -> None:
    assert MARKET_WS_URL == "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    assert PING_INTERVAL_S == 10.0
    assert DEFAULT_SNAPSHOT_SECONDS == 60.0


def test_subscription_frame_matches_documented_shape() -> None:
    frame = subscription_frame(["yes-token", "no-token"])

    assert json.loads(frame) == {
        "assets_ids": ["yes-token", "no-token"],
        "type": "market",
    }


def test_instrument_id_round_trip() -> None:
    assert instrument_id_for_market("0xabc", "12345") == "0xabc-12345.POLYMARKET"


def test_millis_to_datetime_uses_venue_milliseconds() -> None:
    assert millis_to_datetime("1782753357257") == VENUE_TS
    assert millis_to_datetime(1782753357257) == VENUE_TS


def test_millis_to_datetime_rejects_missing_or_invalid_timestamp() -> None:
    with pytest.raises(WssTickError, match="timestamp"):
        millis_to_datetime(None)
    with pytest.raises(WssTickError, match="timestamp"):
        millis_to_datetime("not-a-timestamp")


def test_decode_messages_accepts_object_and_batch() -> None:
    assert decode_messages(json.dumps(BOOK)) == (BOOK,)
    assert decode_messages(json.dumps([BOOK, LAST_TRADE])) == (BOOK, LAST_TRADE)


def test_decode_messages_ignores_heartbeat_frames() -> None:
    assert decode_messages("PING") == ()
    assert decode_messages("pong") == ()
    assert decode_messages("  ") == ()


def test_decode_messages_rejects_invalid_json() -> None:
    with pytest.raises(WssTickError, match="decode"):
        decode_messages("{not-json")


def test_book_levels_map_bids_and_asks_to_price_levels() -> None:
    levels = book_levels_from_message(BOOK)

    assert [level.action for level in levels] == ["ADD", "ADD", "ADD", "ADD"]
    assert [level.side for level in levels] == ["BUY", "BUY", "SELL", "SELL"]
    assert [level.price for level in levels] == ["0.08", "0.09", "0.99", "0.98"]
    assert [level.size for level in levels] == [
        "33343.4",
        "163939.58",
        "218442.27",
        "13229.55",
    ]
    assert all(level.order_id is None for level in levels)


def test_book_levels_reject_invalid_price() -> None:
    message = {"event_type": "book", "bids": [{"price": "oops", "size": "1"}], "asks": []}
    with pytest.raises(WssTickError, match="price"):
        book_levels_from_message(message)


def test_book_levels_accept_empty_side() -> None:
    assert book_levels_from_message({"event_type": "book", "bids": [], "asks": None}) == ()


def test_price_change_levels_map_asset_side_and_size() -> None:
    levels = price_change_levels(PRICE_CHANGE)

    assert len(levels) == 1
    token_id, level = levels[0]
    assert token_id == "yes-token"
    assert level.action == "UPDATE"
    assert level.side == "BUY"
    assert level.price == "0.08"
    assert level.size == "33343.4"


def test_price_change_rejects_unknown_side() -> None:
    message = {
        "event_type": "price_change",
        "price_changes": [
            {"asset_id": "yes-token", "price": "0.08", "size": "1", "side": "SIDEWAYS"}
        ],
    }
    with pytest.raises(WssTickError, match="side"):
        price_change_levels(message)


def test_quote_record_uses_venue_time_and_local_receipt() -> None:
    record = quote_record_from_top(
        token_id="yes-token",
        instrument_id="0xabc-yes-token.POLYMARKET",
        market_id="market-1",
        best_bid=Decimal("0.09"),
        bid_size=Decimal("163939.58"),
        best_ask=Decimal("0.98"),
        ask_size=Decimal("13229.55"),
        observed_at=VENUE_TS,
        received_at=RECEIVED_AT,
    )

    assert record.bid_price == Decimal("0.09")
    assert record.bid_size == Decimal("163939.58")
    assert record.ask_price == Decimal("0.98")
    assert record.ask_size == Decimal("13229.55")
    assert record.observed_at == VENUE_TS
    assert record.received_at == RECEIVED_AT
    assert record.market_id == "market-1"


def test_trade_record_from_last_trade_price() -> None:
    record = trade_record_from_message(
        LAST_TRADE,
        token_id="yes-token",
        instrument_id="0xabc-yes-token.POLYMARKET",
        market_id="market-1",
        received_at=RECEIVED_AT,
    )

    assert record.price == Decimal("0.08")
    assert record.size == Decimal("219.217767")
    assert record.aggressor_side == "SELL"
    assert record.exchange_trade_id == "0xeeefff"
    assert record.observed_at == VENUE_TS
    assert record.received_at == RECEIVED_AT


def test_trade_record_rejects_invalid_price() -> None:
    message = dict(LAST_TRADE, price="not-a-price")
    with pytest.raises(WssTickError, match="price"):
        trade_record_from_message(
            message,
            token_id="yes-token",
            instrument_id="0xabc-yes-token.POLYMARKET",
            market_id=None,
            received_at=RECEIVED_AT,
        )


def test_book_snapshot_record_is_snapshot_and_sorted() -> None:
    record = book_snapshot_record(
        token_id="yes-token",
        instrument_id="0xabc-yes-token.POLYMARKET",
        market_id="market-1",
        bids={Decimal("0.09"): Decimal("10"), Decimal("0.08"): Decimal("5")},
        asks={Decimal("0.98"): Decimal("7")},
        observed_at=VENUE_TS,
        received_at=RECEIVED_AT,
    )

    assert record.is_snapshot is True
    assert record.observed_at == VENUE_TS
    assert record.received_at == RECEIVED_AT
    assert record.sequence == snapshot_sequence(VENUE_TS)
    assert [(level.side, level.price, level.size) for level in record.levels] == [
        ("BUY", "0.08", "5"),
        ("BUY", "0.09", "10"),
        ("SELL", "0.98", "7"),
    ]


def test_snapshot_sequence_is_deterministic_so_on_conflict_dedupes() -> None:
    # The table's unique key is (token_id, observed_at, sequence) and Postgres
    # treats NULLs as distinct, so the sequence must be non-null and stable.
    assert snapshot_sequence(VENUE_TS) == snapshot_sequence(VENUE_TS)
    assert snapshot_sequence(VENUE_TS) == 1782753357257
    assert snapshot_sequence(datetime(2026, 6, 29, 17, 16, 57, 257000, tzinfo=UTC)) != (
        snapshot_sequence(VENUE_TS)
    )
