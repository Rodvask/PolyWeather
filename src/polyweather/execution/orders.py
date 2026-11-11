"""Venue-neutral order intents and execution contracts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from hashlib import sha256

SHARE_DECIMALS = 2


def floor_shares(quantity: float) -> float:
    """CLOB share sizes use at most two decimals; always round down."""
    factor = 10**SHARE_DECIMALS
    return math.floor(quantity * factor + 1e-9) / factor


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    LIMIT = "LIMIT"


class TimeInForce(StrEnum):
    IOC = "IOC"
    GTC = "GTC"


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """A validated order request shared by backtest/paper and live adapters.

    The intent contains only venue execution fields. Research metadata such as
    the model probability and bracket label lives in ``OrderPlan`` so a live
    adapter can consume the same intent without importing model code.
    """

    client_order_id: str
    market_id: str
    token_id: str
    side: OrderSide
    order_type: OrderType
    time_in_force: TimeInForce
    limit_price: float
    quantity: float
    created_at: datetime
    post_only: bool = False

    def __post_init__(self) -> None:
        if not self.client_order_id:
            raise ValueError("client_order_id is required")
        if not self.market_id or not self.token_id:
            raise ValueError("market_id and token_id are required")
        if not 0.0 < self.limit_price <= 1.0:
            raise ValueError("limit_price must be in (0, 1]")
        if self.quantity <= 0.0:
            raise ValueError("quantity must be positive")
        if self.created_at.tzinfo is None:
            raise ValueError("created_at must be timezone-aware")


def client_order_id(
    prediction_id: int,
    token_id: str,
    config_hash: str,
    quantity: float | None = None,
) -> str:
    """Deterministic ID so retries of the same decision are idempotent.

    Quantity is included when supplied so a risk-resized intent cannot collide
    with the original full-size intent.
    """
    material = f"{prediction_id}:{token_id}:{config_hash}"
    if quantity is not None:
        material = f"{material}:{quantity:.8f}"
    digest = sha256(material.encode()).hexdigest()[:32]
    return f"pw-{digest}"
