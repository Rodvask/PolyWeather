from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from polyweather.data.data_api import (
    ACTIVITY_IDENTITY_FIELDS,
    TRADE_IDENTITY_FIELDS,
    DataApiClient,
    DataApiError,
    parse_activity,
    parse_trade,
    row_hash,
)

TRADE = {
    "proxy_wallet": "0xabc",
    "side": "BUY",
    "token_id": "123",
    "condition_id": "0x" + "a" * 64,
    "size": 10.5,
    "price": 0.42,
    "timestamp": 1_780_000_000,
    "transaction_hash": "0xtx",
    "outcome_index": 0,
    "title": "weather",
}

ACTIVITY = {
    "proxy_wallet": "0xabc",
    "condition_id": "0x" + "a" * 64,
    "token_id": "123",
    "type": "TRADE",
    "side": "BUY",
    "size": 10.5,
    "usdc_size": 4.41,
    "price": 0.42,
    "timestamp": 1_780_000_000,
    "transaction_hash": "0xtx",
    "outcome_index": 0,
}


def test_parse_trade_preserves_seconds_and_decimal_values() -> None:
    trade = parse_trade(TRADE)
    assert trade.price == Decimal("0.42")
    assert trade.size == Decimal("10.5")
    assert trade.observed_at == datetime(2026, 5, 28, 20, 26, 40, tzinfo=UTC)
    assert trade.proxy_wallet == "0xabc"
    assert trade.side == "BUY"
    assert trade.row_hash == row_hash(TRADE, TRADE_IDENTITY_FIELDS)


def test_enrichment_changes_do_not_change_trade_identity() -> None:
    original = parse_trade(TRADE)
    enriched = parse_trade(
        {
            **TRADE,
            "title": "renamed market",
            "name": "another profile",
            "profile_image": "https://example.test/new.png",
        },
    )
    assert enriched.row_hash == original.row_hash


def test_parse_activity_allows_null_price() -> None:
    activity = parse_activity({**ACTIVITY, "price": None, "type": "REDEEM"})
    assert activity.price is None
    assert activity.usdc_size == Decimal("4.41")
    assert activity.activity_type == "REDEEM"
    assert activity.row_hash == row_hash(
        {**ACTIVITY, "price": None, "type": "REDEEM"},
        ACTIVITY_IDENTITY_FIELDS,
    )


def test_trade_requires_identity_and_price() -> None:
    with pytest.raises(DataApiError):
        parse_trade({**TRADE, "token_id": ""})
    with pytest.raises(DataApiError):
        parse_trade({**TRADE, "price": None})


async def test_trade_client_follows_cursor_and_keeps_filters() -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={"data": [TRADE], "pagination": {"next_cursor": "next"}},
            )
        return httpx.Response(
            200,
            json={
                "data": [{**TRADE, "proxy_wallet": "0xdef", "timestamp": 1_780_000_001}],
                "pagination": {"next_cursor": None},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DataApiClient(http=http)
        trades = [
            trade
            async for trade in client.iter_trades(
                condition=TRADE["condition_id"],
                limit=1,
                taker_only=True,
            )
        ]

    assert len(trades) == 2
    assert calls[0]["condition"] == TRADE["condition_id"]
    assert calls[0]["limit"] == "1"
    assert calls[0]["taker_only"] == "true"
    assert calls[1]["cursor"] == "next"
    assert calls[1]["condition"] == TRADE["condition_id"]


async def test_activity_client_requires_user_and_follows_cursor() -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={"data": [ACTIVITY], "pagination": {"next_cursor": None}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DataApiClient(http=http)
        rows = [
            row
            async for row in client.iter_activity(
                user="0xabc",
                condition=TRADE["condition_id"],
                types="TRADE,REDEEM",
                limit=2,
            )
        ]

    assert len(rows) == 1
    assert seen[0]["user"] == "0xabc"
    assert seen[0]["type"] == "TRADE,REDEEM"
    assert seen[0]["condition"] == TRADE["condition_id"]


async def test_client_rejects_unexpected_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DataApiClient(http=http, max_retries=0)
        with pytest.raises(DataApiError):
            _ = [
                trade
                async for trade in client.iter_trades(condition=TRADE["condition_id"])
            ]
