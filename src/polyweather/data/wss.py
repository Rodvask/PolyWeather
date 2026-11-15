"""Polymarket CLOB market-stream tick normalization helpers.

The NautilusTrader Polymarket data client owns the WebSocket connection,
reconnect logic, and instrument cache. This module only converts its
``QuoteTick``/``TradeTick`` objects into append-only storage records.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from polyweather.domain.models import (
    QuoteTickRecord,
    TradeTickRecord,
    WssBookLevel,
    WssBookUpdateRecord,
)


class WssTickError(ValueError):
    """Raised when a tick cannot be mapped to a token or valid decimal."""


def instrument_id_for_market(condition_id: str, token_id: str) -> str:
    if not condition_id or not token_id:
        raise WssTickError("condition_id and token_id are required")
    return f"{condition_id}-{token_id}.POLYMARKET"


def token_id_from_instrument_id(instrument_id: str) -> str:
    base = instrument_id.split(".", 1)[0]
    if "-" not in base:
        raise WssTickError(f"unexpected instrument id: {instrument_id!r}")
    token_id = base.rsplit("-", 1)[1]
    if not token_id:
        raise WssTickError(f"unexpected instrument id: {instrument_id!r}")
    return token_id


def nanos_to_datetime(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1_000_000_000, tz=UTC)


def _decimal(value: Any, *, field: str) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise WssTickError(f"invalid {field}: {value!r}") from exc


def _side(value: Any) -> str | None:
    if value is None:
        return None
    return getattr(value, "name", str(value))


def quote_record_from_tick(
    tick: Any,
    *,
    token_id: str,
    instrument_id: str,
    market_id: str | None,
    source: str = "wss",
) -> QuoteTickRecord:
    return QuoteTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id=market_id,
        bid_price=_decimal(tick.bid_price, field="bid_price"),
        ask_price=_decimal(tick.ask_price, field="ask_price"),
        bid_size=_decimal(tick.bid_size, field="bid_size"),
        ask_size=_decimal(tick.ask_size, field="ask_size"),
        observed_at=nanos_to_datetime(int(tick.ts_event)),
        received_at=nanos_to_datetime(int(tick.ts_init)),
        source=source,
    )


def trade_record_from_tick(
    tick: Any,
    *,
    token_id: str,
    instrument_id: str,
    market_id: str | None,
    source: str = "wss",
) -> TradeTickRecord:
    price = _decimal(tick.price, field="price")
    size = _decimal(tick.size, field="size")
    if price is None or size is None:
        raise WssTickError("trade tick has no price or size")
    return TradeTickRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id=market_id,
        price=price,
        size=size,
        aggressor_side=_side(getattr(tick, "aggressor_side", None)),
        exchange_trade_id=(
            str(tick.trade_id) if getattr(tick, "trade_id", None) is not None else None
        ),
        observed_at=nanos_to_datetime(int(tick.ts_event)),
        received_at=nanos_to_datetime(int(tick.ts_init)),
        source=source,
    )


def _book_level(delta: Any) -> WssBookLevel:
    action = getattr(delta, "action", None)
    action_name = getattr(action, "name", str(action) if action is not None else "UNKNOWN")
    order = getattr(delta, "order", None)
    if order is None:
        return WssBookLevel(action=action_name, side=None, price="0", size="0")
    side = getattr(order, "side", None)
    order_id = getattr(order, "order_id", None)
    return WssBookLevel(
        action=action_name,
        side=getattr(side, "name", str(side) if side is not None else None),
        price=str(getattr(order, "price", "")),
        size=str(getattr(order, "size", "")),
        order_id=int(order_id) if order_id is not None else None,
    )


def book_update_record_from_deltas(
    deltas: Any,
    *,
    token_id: str,
    instrument_id: str,
    market_id: str | None,
    source: str = "wss",
) -> WssBookUpdateRecord:
    sequence = getattr(deltas, "sequence", None)
    levels = tuple(_book_level(delta) for delta in getattr(deltas, "deltas", ()))
    return WssBookUpdateRecord(
        token_id=token_id,
        instrument_id=instrument_id,
        market_id=market_id,
        sequence=int(sequence) if sequence is not None else None,
        observed_at=nanos_to_datetime(int(deltas.ts_event)),
        received_at=nanos_to_datetime(int(deltas.ts_init)),
        source=source,
        is_snapshot=bool(getattr(deltas, "is_snapshot", False)),
        levels=levels,
    )
