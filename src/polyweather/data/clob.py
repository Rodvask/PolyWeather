"""Read-only Polymarket CLOB client."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx


class ClobError(RuntimeError):
    """Raised when CLOB returns an unusable response."""


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: Decimal
    size: Decimal


@dataclass(frozen=True, slots=True)
class OrderBook:
    token_id: str
    market: str | None
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    tick_size: Decimal | None
    min_order_size: Decimal | None
    neg_risk: bool | None
    timestamp: str | None

    @property
    def best_bid(self) -> BookLevel | None:
        return max(self.bids, key=lambda level: level.price, default=None)

    @property
    def best_ask(self) -> BookLevel | None:
        return min(self.asks, key=lambda level: level.price, default=None)

    @property
    def mid(self) -> Decimal | None:
        best_bid = self.best_bid
        best_ask = self.best_ask
        if best_bid is None or best_ask is None:
            return None
        return (best_bid.price + best_ask.price) / Decimal(2)

    @property
    def spread(self) -> Decimal | None:
        best_bid = self.best_bid
        best_ask = self.best_ask
        if best_bid is None or best_ask is None:
            return None
        return best_ask.price - best_bid.price


@dataclass(frozen=True, slots=True)
class PricePoint:
    timestamp: int
    price: Decimal


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError):
        return None


def _levels(raw: Any) -> tuple[BookLevel, ...]:
    levels: list[BookLevel] = []
    if not isinstance(raw, list):
        return ()
    for item in raw:
        if not isinstance(item, dict):
            continue
        price = _decimal(item.get("price"))
        size = _decimal(item.get("size"))
        if price is not None and size is not None:
            levels.append(BookLevel(price=price, size=size))
    return tuple(levels)


def parse_order_book(token_id: str, payload: dict[str, Any]) -> OrderBook:
    return OrderBook(
        token_id=token_id,
        market=payload.get("market"),
        bids=_levels(payload.get("bids")),
        asks=_levels(payload.get("asks")),
        tick_size=_decimal(payload.get("tick_size")),
        min_order_size=_decimal(payload.get("min_order_size")),
        neg_risk=payload.get("neg_risk"),
        timestamp=str(payload.get("timestamp")) if payload.get("timestamp") is not None else None,
    )


class ClobClient:
    def __init__(
        self,
        base_url: str = "https://clob.polymarket.com",
        *,
        timeout: float = 15.0,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None

    async def __aenter__(self) -> ClobClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if self._http is None:
            raise RuntimeError("ClobClient must be used as an async context manager")
        response = await self._http.get(path, params=params)
        response.raise_for_status()
        return response.json()

    async def get_book(self, token_id: str) -> OrderBook:
        data = await self._get("/book", {"token_id": token_id})
        if not isinstance(data, dict):
            raise ClobError(f"unexpected /book payload: {type(data).__name__}")
        return parse_order_book(token_id, data)

    async def get_price_history(
        self,
        token_id: str,
        *,
        interval: str | None = None,
        fidelity: int = 1,
        start_ts: int | None = None,
        end_ts: int | None = None,
    ) -> tuple[PricePoint, ...]:
        params: dict[str, Any] = {"market": token_id, "fidelity": fidelity}
        if interval is not None:
            params["interval"] = interval
        if start_ts is not None:
            params["startTs"] = start_ts
        if end_ts is not None:
            params["endTs"] = end_ts
        data = await self._get("/prices-history", params)
        if not isinstance(data, dict) or not isinstance(data.get("history"), list):
            raise ClobError(f"unexpected /prices-history payload: {type(data).__name__}")
        return tuple(
            PricePoint(
                timestamp=int(item["t"]),
                price=Decimal(str(item["p"])),
            )
            for item in data["history"]
            if isinstance(item, dict) and "t" in item and "p" in item
        )

    async def get_midpoint(self, token_id: str) -> Decimal | None:
        data = await self._get("/midpoint", {"token_id": token_id})
        if not isinstance(data, dict):
            return None
        return _decimal(data.get("mid"))
