"""Tests for CLOB market-stream tick normalization."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from polyweather.data.wss import (
    WssTickError,
    book_update_record_from_deltas,
    instrument_id_for_market,
    nanos_to_datetime,
    quote_record_from_tick,
    token_id_from_instrument_id,
    trade_record_from_tick,
)


def test_instrument_id_round_trip() -> None:
    instrument_id = instrument_id_for_market("0xabc", "12345")
    assert instrument_id == "0xabc-12345.POLYMARKET"
    assert token_id_from_instrument_id(instrument_id) == "12345"


def test_nanos_to_datetime_is_utc() -> None:
    assert nanos_to_datetime(1_700_000_000_000_000_000) == datetime(
        2023, 11, 14, 22, 13, 20, tzinfo=UTC
    )


def test_quote_record_normalizes_decimals_and_timestamps() -> None:
    tick = SimpleNamespace(
        bid_price=Decimal("0.12"),
        ask_price=Decimal("0.13"),
        bid_size=Decimal("100"),
        ask_size=Decimal("200"),
        ts_event=1_700_000_000_000_000_000,
        ts_init=1_700_000_001_000_000_000,
    )
    record = quote_record_from_tick(
        tick,
        token_id="12345",
        instrument_id="0xabc-12345.POLYMARKET",
        market_id="market-1",
    )
    assert record.bid_price == Decimal("0.12")
    assert record.ask_price == Decimal("0.13")
    assert record.bid_size == Decimal("100")
    assert record.ask_size == Decimal("200")
    assert record.observed_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    assert record.received_at == datetime(2023, 11, 14, 22, 13, 21, tzinfo=UTC)
    assert record.market_id == "market-1"


def test_trade_record_normalizes_side_and_id() -> None:
    class Side:
        name = "BUY"

    tick = SimpleNamespace(
        price=Decimal("0.42"),
        size=Decimal("5"),
        aggressor_side=Side(),
        trade_id="trade-1",
        ts_event=1_700_000_000_000_000_000,
        ts_init=1_700_000_000_000_000_000,
    )
    record = trade_record_from_tick(
        tick,
        token_id="12345",
        instrument_id="0xabc-12345.POLYMARKET",
        market_id=None,
    )
    assert record.price == Decimal("0.42")
    assert record.size == Decimal("5")
    assert record.aggressor_side == "BUY"
    assert record.exchange_trade_id == "trade-1"


def test_invalid_decimal_rejected() -> None:
    tick = SimpleNamespace(
        price="not-a-price",
        size=Decimal("5"),
        aggressor_side=None,
        trade_id=None,
        ts_event=0,
        ts_init=0,
    )
    with pytest.raises(WssTickError):
        trade_record_from_tick(
            tick,
            token_id="12345",
            instrument_id="0xabc-12345.POLYMARKET",
            market_id=None,
        )


@pytest.mark.parametrize(("is_snapshot", "expected"), [(True, True), (False, False)])
def test_book_update_record_marks_snapshot(
    is_snapshot: bool,
    expected: bool,
) -> None:
    deltas = SimpleNamespace(
        sequence=7,
        ts_event=1_700_000_000_000_000_000,
        ts_init=1_700_000_001_000_000_000,
        is_snapshot=is_snapshot,
        deltas=(
            SimpleNamespace(
                action=SimpleNamespace(name="ADD"),
                order=SimpleNamespace(
                    side=SimpleNamespace(name="BUY"),
                    price=Decimal("0.42"),
                    size=Decimal("10"),
                    order_id=123,
                ),
            ),
            SimpleNamespace(
                action=SimpleNamespace(name="DELETE"),
                order=SimpleNamespace(
                    side=SimpleNamespace(name="SELL"),
                    price=Decimal("0.55"),
                    size=Decimal("5"),
                    order_id=124,
                ),
            ),
        ),
    )

    record = book_update_record_from_deltas(
        deltas,
        token_id="12345",
        instrument_id="0xabc-12345.POLYMARKET",
        market_id="market-1",
    )

    assert record.is_snapshot is expected
    assert record.sequence == 7
    assert [level.action for level in record.levels] == ["ADD", "DELETE"]
    assert [level.side for level in record.levels] == ["BUY", "SELL"]
    assert [level.price for level in record.levels] == ["0.42", "0.55"]
    assert [level.size for level in record.levels] == ["10", "5"]
    assert [level.order_id for level in record.levels] == [123, 124]
    assert record.observed_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    assert record.received_at == datetime(2023, 11, 14, 22, 13, 21, tzinfo=UTC)
