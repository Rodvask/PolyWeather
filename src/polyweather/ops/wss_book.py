"""In-memory L2 book of one outcome token, built from WSS price levels."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from polyweather.domain.models import WssBookLevel


@dataclass(slots=True)
class ReplayedBook:
    bids: dict[Decimal, Decimal] = field(default_factory=dict)
    asks: dict[Decimal, Decimal] = field(default_factory=dict)

    def clear(self) -> None:
        self.bids.clear()
        self.asks.clear()

    def apply_level(self, level: WssBookLevel) -> None:
        action = level.action.upper()
        if action == "CLEAR":
            self.clear()
            return
        side = level.side
        if side not in {"BUY", "SELL"}:
            raise ValueError(f"level has no usable side: {level!r}")
        book = self.bids if side == "BUY" else self.asks
        price = Decimal(level.price)
        size = Decimal(level.size)
        if action in {"ADD", "UPDATE"}:
            if size <= 0:
                book.pop(price, None)
            else:
                book[price] = size
        elif action == "DELETE":
            book.pop(price, None)
        else:
            raise ValueError(f"unknown book action: {action!r}")

    def apply_snapshot(self, levels: Iterable[WssBookLevel]) -> None:
        self.clear()
        for level in levels:
            self.apply_level(level)

    @property
    def best_bid(self) -> Decimal | None:
        return max(self.bids) if self.bids else None

    @property
    def best_ask(self) -> Decimal | None:
        return min(self.asks) if self.asks else None

    @property
    def mid(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / Decimal(2)

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask - self.best_bid

    def depth_at(self, max_price: Decimal) -> tuple[Decimal, int]:
        depth = Decimal(0)
        levels = 0
        for price, size in self.asks.items():
            if price <= max_price and size > 0:
                depth += size
                levels += 1
        return depth, levels
