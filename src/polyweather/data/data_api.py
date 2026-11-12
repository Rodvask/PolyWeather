"""Read-only Polymarket Data API v2 feeds.

The Data API trade ``side`` is the wallet's side (BUY/SELL), not the
aggressor side used by the CLOB WebSocket. Feed rows therefore live in their
own tables instead of being conflated with ``trade_ticks``. Timestamps are
block timestamps with one-second resolution.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

import httpx


class DataApiError(RuntimeError):
    """Raised when the Data API returns an unusable response."""


def _decimal(value: Any, *, field: str, optional: bool = False) -> Decimal | None:
    if value is None or value == "":
        if optional:
            return None
        raise DataApiError(f"missing {field}")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise DataApiError(f"invalid {field}: {value!r}") from exc


def _integer(value: Any, *, field: str, optional: bool = False) -> int | None:
    if value is None or value == "":
        if optional:
            return None
        raise DataApiError(f"missing {field}")
    try:
        return int(value)
    except (ValueError, TypeError) as exc:
        raise DataApiError(f"invalid {field}: {value!r}") from exc


TRADE_IDENTITY_FIELDS = (
    "condition_id",
    "token_id",
    "proxy_wallet",
    "side",
    "price",
    "size",
    "timestamp",
    "transaction_hash",
    "outcome_index",
)

ACTIVITY_IDENTITY_FIELDS = (
    "proxy_wallet",
    "condition_id",
    "token_id",
    "type",
    "side",
    "price",
    "size",
    "usdc_size",
    "timestamp",
    "transaction_hash",
    "outcome_index",
)


def row_hash(
    raw: dict[str, Any],
    fields: tuple[str, ...] | None = None,
) -> str:
    """Stable identity for a feed row; enrichment changes do not duplicate it."""
    source = raw if fields is None else {key: raw.get(key) for key in fields}
    encoded = json.dumps(source, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class DataApiTrade:
    condition_id: str
    token_id: str
    proxy_wallet: str | None
    side: str | None
    price: Decimal
    size: Decimal
    observed_at: datetime
    transaction_hash: str | None
    outcome_index: int | None
    raw: dict[str, Any]
    row_hash: str


@dataclass(frozen=True, slots=True)
class DataApiActivity:
    proxy_wallet: str
    condition_id: str | None
    token_id: str | None
    activity_type: str
    side: str | None
    price: Decimal | None
    size: Decimal | None
    usdc_size: Decimal | None
    observed_at: datetime
    transaction_hash: str | None
    outcome_index: int | None
    raw: dict[str, Any]
    row_hash: str


def parse_trade(item: dict[str, Any]) -> DataApiTrade:
    condition_id = str(item.get("condition_id") or "")
    token_id = str(item.get("token_id") or "")
    if not condition_id or not token_id:
        raise DataApiError("trade is missing condition_id or token_id")
    timestamp = _integer(item.get("timestamp"), field="timestamp")
    return DataApiTrade(
        condition_id=condition_id,
        token_id=token_id,
        proxy_wallet=str(item["proxy_wallet"]) if item.get("proxy_wallet") else None,
        side=str(item["side"]) if item.get("side") else None,
        price=cast(Decimal, _decimal(item.get("price"), field="price")),
        size=cast(Decimal, _decimal(item.get("size"), field="size")),
        observed_at=datetime.fromtimestamp(timestamp, tz=UTC),
        transaction_hash=(
            str(item["transaction_hash"]) if item.get("transaction_hash") else None
        ),
        outcome_index=_integer(item.get("outcome_index"), field="outcome_index", optional=True),
        raw=item,
        row_hash=row_hash(item, TRADE_IDENTITY_FIELDS),
    )


def parse_activity(item: dict[str, Any]) -> DataApiActivity:
    wallet = str(item.get("proxy_wallet") or "")
    activity_type = str(item.get("type") or "")
    if not wallet or not activity_type:
        raise DataApiError("activity is missing proxy_wallet or type")
    timestamp = _integer(item.get("timestamp"), field="timestamp")
    return DataApiActivity(
        proxy_wallet=wallet,
        condition_id=str(item["condition_id"]) if item.get("condition_id") else None,
        token_id=str(item["token_id"]) if item.get("token_id") else None,
        activity_type=activity_type,
        side=str(item["side"]) if item.get("side") else None,
        price=_decimal(item.get("price"), field="price", optional=True),
        size=_decimal(item.get("size"), field="size", optional=True),
        usdc_size=_decimal(item.get("usdc_size"), field="usdc_size", optional=True),
        observed_at=datetime.fromtimestamp(timestamp, tz=UTC),
        transaction_hash=(
            str(item["transaction_hash"]) if item.get("transaction_hash") else None
        ),
        outcome_index=_integer(item.get("outcome_index"), field="outcome_index", optional=True),
        raw=item,
        row_hash=row_hash(item, ACTIVITY_IDENTITY_FIELDS),
    )


class DataApiClient:
    def __init__(
        self,
        base_url: str = "https://data-api.polymarket.com",
        *,
        timeout: float = 30.0,
        http: httpx.AsyncClient | None = None,
        max_retries: int = 3,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None
        self._max_retries = max_retries

    async def __aenter__(self) -> DataApiClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._http is None:
            raise RuntimeError("DataApiClient must be used as an async context manager")
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._http.get(
                    f"{self._base_url}{path}",
                    params=params,
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    break
                await asyncio.sleep(min(2**attempt, 8))
                continue
            if response.status_code in {429, 503} and attempt < self._max_retries:
                try:
                    delay = float(response.headers.get("Retry-After", "1"))
                except ValueError:
                    delay = 1.0
                await asyncio.sleep(min(max(delay, 0.1), 30.0))
                continue
            if response.is_error:
                raise DataApiError(
                    f"Data API {response.status_code}: {response.text[:300]}",
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise DataApiError("Data API returned invalid JSON") from exc
            if not isinstance(payload, dict) or "data" not in payload:
                raise DataApiError("Data API returned an unexpected envelope")
            if payload["data"] is None:
                # A documented miss is ``data: null``; normalize it to an
                # empty page so callers do not need a second contract.
                payload["data"] = []
            if not isinstance(payload["data"], list):
                raise DataApiError("Data API returned a non-list data field")
            return payload
        raise DataApiError(f"Data API request failed after retries: {last_error}")

    async def iter_trades(
        self,
        *,
        condition: str | None = None,
        event_id: str | None = None,
        user: str | None = None,
        limit: int = 500,
        max_pages: int = 1000,
        taker_only: bool = True,
    ) -> AsyncIterator[DataApiTrade]:
        if not any((condition, event_id, user)):
            raise ValueError("one of condition, event_id or user is required")
        params: dict[str, Any] = {
            "limit": limit,
            "taker_only": str(taker_only).lower(),
        }
        if condition:
            params["condition"] = condition
        if event_id:
            params["event_id"] = event_id
        if user:
            params["user"] = user
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(max_pages):
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/v2/trades", params)
            for item in payload["data"]:
                if isinstance(item, dict):
                    yield parse_trade(item)
            pagination = payload.get("pagination")
            cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
            if not cursor or cursor in seen:
                return
            seen.add(cursor)

    async def iter_activity(
        self,
        *,
        user: str,
        condition: str | None = None,
        types: str | None = None,
        limit: int = 500,
        max_pages: int = 1000,
    ) -> AsyncIterator[DataApiActivity]:
        if not user:
            raise ValueError("user is required")
        params: dict[str, Any] = {"user": user, "limit": limit}
        if condition:
            params["condition"] = condition
        if types:
            params["type"] = types
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(max_pages):
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/v2/activity", params)
            for item in payload["data"]:
                if isinstance(item, dict):
                    yield parse_activity(item)
            pagination = payload.get("pagination")
            cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
            if not cursor or cursor in seen:
                return
            seen.add(cursor)
