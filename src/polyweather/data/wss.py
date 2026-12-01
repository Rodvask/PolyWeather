"""Polymarket CLOB market-stream normalization.

The collector talks directly to Polymarket's public market channel
(``wss://ws-subscriptions-clob.polymarket.com/ws/market``) through the
``websockets`` library. This module owns the pure parts of that contract: the
subscription frame, frame decoding, venue-timestamp conversion, and the mapping
from raw ``book`` / ``price_change`` / ``last_trade_price`` messages to storage
records.

Wire reference: https://docs.polymarket.com/market-data/realtime-data
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from polyweather.domain.models import (
    QuoteTickRecord,
    TradeTickRecord,
    WssBookLevel,
    WssBookUpdateRecord,
)

MARKET_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
"""Public market channel; no credentials are required."""

PING_INTERVAL_S = 10.0
"""Application-level heartbeat: send the text frame ``PING`` this often."""

DEFAULT_SNAPSHOT_SECONDS = 60.0
"""Default floor between two stored full-book snapshots for one token."""


class WssTickError(ValueError):
    """Raised when a market-channel message cannot be mapped to a record."""


def instrument_id_for_market(condition_id: str, token_id: str) -> str:
    """Return the ``instrument_id`` used for a token by stored WSS rows."""
    if not condition_id or not token_id:
        raise WssTickError("condition_id and token_id are required")
    return f"{condition_id}-{token_id}.POLYMARKET"


def subscription_frame(token_ids: Iterable[str]) -> str:
    """Return the documented ``market`` subscription frame."""
    return json.dumps({"assets_ids": list(token_ids), "type": "market"})


def decode_messages(frame: str | bytes) -> tuple[dict[str, Any], ...]:
    """Decode one frame into message dicts.

    The channel may send a single event object or a batch array, and answers
    the application heartbeat with plain ``PONG`` text; heartbeats yield no
    messages.
    """
    text = frame.decode() if isinstance(frame, bytes) else frame
    stripped = text.strip()
    if not stripped or stripped.upper() in {"PING", "PONG"}:
        return ()
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise WssTickError(f"cannot decode market frame: {stripped[:120]!r}") from exc
    items = payload if isinstance(payload, list) else [payload]
    return tuple(item for item in items if isinstance(item, dict))


def millis_to_datetime(value: Any) -> datetime:
    """Convert the venue's millisecond timestamp into an aware UTC datetime."""
    if value is None:
        raise WssTickError("message has no timestamp")
    try:
        millis = int(str(value))
    except (TypeError, ValueError) as exc:
        raise WssTickError(f"invalid timestamp: {value!r}") from exc
    return datetime.fromtimestamp(millis / 1_000, tz=UTC)


def snapshot_sequence(observed_at: datetime) -> int:
    """Return the dedupe sequence for a full-book snapshot.

    ``wss_book_updates`` is unique on ``(token_id, observed_at, sequence)`` and
    Postgres treats a NULL sequence as distinct, so every snapshot needs a
    non-null value. Deriving it from the venue timestamp keeps the key stable
    across retries and process restarts, which lets ``ON CONFLICT DO NOTHING``
    dedupe a re-sent snapshot.
    """
    return int(observed_at.timestamp() * 1_000)


def _decimal(value: Any, *, field: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise WssTickError(f"invalid {field}: {value!r}") from exc


def _level(item: Mapping[str, Any], *, side: str, action: str) -> WssBookLevel:
    price = item.get("price")
    size = item.get("size")
    if price is None or size is None:
        raise WssTickError(f"{side} level has no price or size: {item!r}")
    _decimal(price, field="price")
    _decimal(size, field="size")
    return WssBookLevel(action=action, side=side, price=str(price), size=str(size))


def book_levels_from_message(message: Mapping[str, Any]) -> tuple[WssBookLevel, ...]:
    """Return the full book of a ``book`` message as price levels."""
    levels: list[WssBookLevel] = []
    for side, key in (("BUY", "bids"), ("SELL", "asks")):
        for item in message.get(key) or ():
            levels.append(_level(item, side=side, action="ADD"))
    return tuple(levels)


def price_change_levels(
    message: Mapping[str, Any],
) -> tuple[tuple[str, WssBookLevel], ...]:
    """Return ``(token_id, level)`` pairs of a ``price_change`` message."""
    changes: list[tuple[str, WssBookLevel]] = []
    for item in message.get("price_changes") or ():
        token_id = item.get("asset_id")
        if not token_id:
            raise WssTickError(f"price change has no asset_id: {item!r}")
        side = item.get("side")
        if side not in {"BUY", "SELL"}:
            raise WssTickError(f"invalid price change side: {side!r}")
        changes.append(
            (
                str(token_id),
                _level(item, side=side, action="UPDATE"),
            )
        )
    return tuple(changes)


def quote_record_from_top(
    *,
    token_id: str,
    instrument_id: str,
    market_id: str | None,
    best_bid: Decimal | None,
    bid_size: Decimal | None,
    best_ask: Decimal | None,
    ask_size: Decimal | None,
    observed_at: datetime,
    received_at: datetime,
    source: str = "wss",
) -> QuoteTickRecord:
    """Build a top-of-book record from the local book's best levels."""
    return QuoteTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id=market_id,
        bid_price=best_bid,
        ask_price=best_ask,
        bid_size=bid_size,
        ask_size=ask_size,
        observed_at=observed_at,
        received_at=received_at,
        source=source,
    )


def trade_record_from_message(
    message: Mapping[str, Any],
    *,
    token_id: str,
    instrument_id: str,
    market_id: str | None,
    received_at: datetime,
    source: str = "wss",
) -> TradeTickRecord:
    """Build a trade record from a ``last_trade_price`` message."""
    price = _decimal(message.get("price"), field="price")
    size = _decimal(message.get("size"), field="size")
    side = message.get("side")
    transaction_hash = message.get("transaction_hash")
    return TradeTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id=market_id,
        price=price,
        size=size,
        aggressor_side=None if side is None else str(side),
        exchange_trade_id=None if transaction_hash is None else str(transaction_hash),
        observed_at=millis_to_datetime(message.get("timestamp")),
        received_at=received_at,
        source=source,
    )


def book_snapshot_record(
    *,
    token_id: str,
    instrument_id: str,
    market_id: str | None,
    bids: Mapping[Decimal, Decimal],
    asks: Mapping[Decimal, Decimal],
    observed_at: datetime,
    received_at: datetime,
    source: str = "wss",
) -> WssBookUpdateRecord:
    """Build a full-book snapshot record from the local L2 book."""
    levels = tuple(
        WssBookLevel(action="ADD", side="BUY", price=str(price), size=str(size))
        for price, size in sorted(bids.items())
    ) + tuple(
        WssBookLevel(action="ADD", side="SELL", price=str(price), size=str(size))
        for price, size in sorted(asks.items())
    )
    return WssBookUpdateRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id=market_id,
        sequence=snapshot_sequence(observed_at),
        observed_at=observed_at,
        received_at=received_at,
        source=source,
        is_snapshot=True,
        levels=levels,
    )
