"""Read-only Polymarket Gamma API client and parsers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import httpx

from polyweather.domain.slugs import WeatherKind, is_weather_event_slug, weather_event_slug


class GammaError(RuntimeError):
    """Raised when Gamma returns an unusable response."""


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _as_decimal(value: Any, default: Decimal | None = None) -> Decimal | None:
    if value is None or value == "":
        return default
    try:
        return Decimal(str(value))
    except (ValueError, TypeError):
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def _as_datetime(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class GammaMarket:
    market_id: str
    event_id: str | None
    event_slug: str | None
    event_title: str | None
    question: str
    group_item_title: str | None
    slug: str | None
    condition_id: str | None
    clob_token_ids: tuple[str, ...]
    position_ids: tuple[str, ...]
    outcomes: tuple[str, ...]
    outcome_prices: tuple[Decimal, ...]
    version: str | None
    market_protocol: str | None
    fees: dict[str, Any]
    fee_schedule: dict[str, Any]
    resolution_status: str | None
    min_order_size: Decimal | None
    tick_size: Decimal | None
    neg_risk: bool
    accepting_orders: bool
    closed: bool
    end_date: datetime | None
    resolution_source: str | None
    description: str
    raw: dict[str, Any]

    @property
    def label(self) -> str:
        return self.group_item_title or self.question

    @property
    def token_ids(self) -> tuple[str, ...]:
        """Return the outcome token IDs selected by the market's version.

        V2 exposes ``positionIds`` as the tradable outcome identifiers. Gamma
        also returns ``clobTokenIds`` during the transition; those are only
        valid for v1 and must not be used as a v2 fallback.
        """
        if self.version == "v2":
            return self.position_ids
        if self.version == "v1":
            return self.clob_token_ids
        # Missing/unknown protocol: the adapter skips these markets. Never
        # fall back to the other ID family and risk trading the wrong asset.
        return ()

    def _outcome_token(self, outcome: str) -> str | None:
        """Return the token for a binary Yes/No outcome, never guess by index.

        Gamma may return outcomes in either order, and an index-only mapping can
        silently point the collector at the opposite token. Weather markets are
        binary; reject ambiguous outcome lists instead of falling back.
        """
        tokens = self.token_ids
        if len(self.outcomes) != 2 or len(tokens) < 2:
            return None
        normalized = tuple(value.strip().lower() for value in self.outcomes)
        if set(normalized) != {"yes", "no"}:
            return None
        try:
            index = normalized.index(outcome.strip().lower())
        except ValueError:
            return None
        if index >= len(tokens):
            return None
        return tokens[index]

    @property
    def yes_token(self) -> str | None:
        return self._outcome_token("Yes")

    @property
    def no_token(self) -> str | None:
        return self._outcome_token("No")


@dataclass(frozen=True, slots=True)
class GammaEvent:
    event_id: str | None
    slug: str | None
    title: str | None
    active: bool
    closed: bool
    neg_risk: bool
    markets: tuple[GammaMarket, ...]
    raw: dict[str, Any]


def parse_gamma_market(market: dict[str, Any], event: dict[str, Any] | None = None) -> GammaMarket:
    event = event or {}
    return GammaMarket(
        market_id=str(market.get("id") or market.get("marketId") or ""),
        event_id=str(event.get("id")) if event.get("id") is not None else None,
        event_slug=event.get("slug"),
        event_title=event.get("title"),
        question=market.get("question") or "",
        group_item_title=market.get("groupItemTitle"),
        slug=market.get("slug"),
        condition_id=market.get("conditionId"),
        clob_token_ids=tuple(str(token) for token in _as_list(market.get("clobTokenIds"))),
        position_ids=tuple(str(token) for token in _as_list(market.get("positionIds"))),
        outcomes=tuple(str(item) for item in _as_list(market.get("outcomes"))),
        outcome_prices=tuple(
            price
            for item in _as_list(market.get("outcomePrices"))
            if (price := _as_decimal(item)) is not None
        ),
        version=market.get("version"),
        market_protocol=market.get("marketProtocol"),
        fees=_as_dict(market.get("fees")),
        fee_schedule=_as_dict(market.get("feeSchedule")),
        resolution_status=market.get("resolutionStatus"),
        min_order_size=_as_decimal(market.get("orderMinSize")),
        tick_size=_as_decimal(market.get("orderPriceMinTickSize")),
        neg_risk=_as_bool(market.get("negRisk")),
        accepting_orders=_as_bool(market.get("acceptingOrders")),
        closed=_as_bool(market.get("closed")),
        end_date=_as_datetime(market.get("endDate")),
        resolution_source=market.get("resolutionSource"),
        description=market.get("description") or "",
        raw=market,
    )


def parse_gamma_event(event: dict[str, Any]) -> GammaEvent:
    markets = tuple(
        parse_gamma_market(market, event)
        for market in _as_list(event.get("markets"))
        if isinstance(market, dict)
    )
    return GammaEvent(
        event_id=str(event.get("id")) if event.get("id") is not None else None,
        slug=event.get("slug"),
        title=event.get("title"),
        active=_as_bool(event.get("active")),
        closed=_as_bool(event.get("closed")),
        neg_risk=_as_bool(event.get("negRisk")),
        markets=markets,
        raw=event,
    )


def is_weather_event(event: GammaEvent) -> bool:
    return is_weather_event_slug(event.slug)


class GammaClient:
    def __init__(
        self,
        base_url: str = "https://gamma-api.polymarket.com",
        *,
        timeout: float = 15.0,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None

    async def __aenter__(self) -> GammaClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _get(
        self, path: str, params: dict[str, Any] | list[tuple[str, Any]] | None = None
    ) -> Any:
        if self._http is None:
            raise RuntimeError("GammaClient must be used as an async context manager")
        response = await self._http.get(path, params=params)
        response.raise_for_status()
        return response.json()

    async def fetch_events(
        self,
        *,
        tag_slug: str | None = "weather",
        slug: str | None = None,
        active: bool | None = True,
        closed: bool = False,
        limit: int = 100,
        offset: int = 0,
        version: str | None = None,
        start_date_min: date | None = None,
        start_date_max: date | None = None,
    ) -> tuple[GammaEvent, ...]:
        # Gamma caps /events at 100 records per response even when limit > 100.
        page_size = max(1, min(limit, 100))
        params: dict[str, Any] = {
            "closed": str(closed).lower(),
            "limit": page_size,
            "offset": offset,
        }
        if active is not None:
            params["active"] = str(active).lower()
        if start_date_min is not None:
            params["start_date_min"] = start_date_min.isoformat()
        if start_date_max is not None:
            params["start_date_max"] = start_date_max.isoformat()
        if tag_slug:
            params["tag_slug"] = tag_slug
        if slug:
            params["slug"] = slug
        if version:
            params["version"] = version
        data = await self._get("/events", params)
        if not isinstance(data, list):
            raise GammaError(f"unexpected /events payload: {type(data).__name__}")
        return tuple(parse_gamma_event(item) for item in data if isinstance(item, dict))

    async def fetch_all_events(
        self,
        *,
        tag_slug: str | None = "weather",
        active: bool | None = True,
        closed: bool = False,
        page_size: int = 100,
        max_pages: int = 30,
        version: str | None = None,
        start_date_min: date | None = None,
        start_date_max: date | None = None,
    ) -> tuple[GammaEvent, ...]:
        """Fetch every page of a Gamma event listing.

        ``tag_slug=weather`` does not reliably include all daily temperature
        events (Nov 10/11 can be absent while Nov 9 is present), so pagination
        alone is not sufficient. Callers that need completeness for recent
        dates must also probe canonical slugs. Historical backfills instead
        use the ``start_date_min``/``start_date_max`` window because legacy
        slugs are not canonical.
        """
        page_size = max(1, min(page_size, 100))
        events: list[GammaEvent] = []
        seen: set[str] = set()
        offset = 0
        for _ in range(max_pages):
            page = await self.fetch_events(
                tag_slug=tag_slug,
                active=active,
                closed=closed,
                limit=page_size,
                offset=offset,
                version=version,
                start_date_min=start_date_min,
                start_date_max=start_date_max,
            )
            if not page:
                break
            for event in page:
                key = event.event_id or event.slug or ""
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                events.append(event)
            if len(page) < page_size:
                break
            offset += len(page)
        return tuple(events)

    async def fetch_event_by_slug(
        self,
        slug: str,
        *,
        version: str | None = None,
    ) -> GammaEvent | None:
        # Gamma's slug index is protocol-scoped: a V2 event is only returned
        # when ``version=v2`` is supplied. Infer it from the canonical prefix so
        # every caller (probes, backfills, settlement lookup) works unchanged.
        if version is None and slug.startswith("polyv2-"):
            version = "v2"
        params: dict[str, Any] = {"slug": slug, "limit": 1}
        if version:
            params["version"] = version
        data = await self._get("/events", params)
        if not isinstance(data, list):
            raise GammaError(f"unexpected /events payload: {type(data).__name__}")
        for item in data:
            if isinstance(item, dict):
                event = parse_gamma_event(item)
                if event.slug == slug:
                    return event
        return None

    async def fetch_events_by_ids(
        self,
        event_ids: Sequence[str],
        *,
        batch_size: int = 50,
    ) -> tuple[GammaEvent, ...]:
        """Fetch events by id, open or closed, ``batch_size`` ids per request.

        Unlike the listings, an id lookup still returns an event after every
        market closed, which is how a finished day's resolution is read.
        """
        ids = list(dict.fromkeys(event_ids))
        events: list[GammaEvent] = []
        for start in range(0, len(ids), max(1, batch_size)):
            chunk = ids[start : start + batch_size]
            data = await self._get("/events", [("id", event_id) for event_id in chunk])
            if not isinstance(data, list):
                raise GammaError(f"unexpected /events payload: {type(data).__name__}")
            wanted = set(chunk)
            events.extend(
                event
                for event in (parse_gamma_event(item) for item in data if isinstance(item, dict))
                if event.event_id in wanted
            )
        return tuple(events)

    async def fetch_events_by_slugs(
        self,
        slugs: list[str],
        *,
        max_concurrency: int = 5,
    ) -> tuple[GammaEvent, ...]:
        semaphore = asyncio.Semaphore(max_concurrency)

        async def one(slug: str) -> GammaEvent | None:
            async with semaphore:
                return await self.fetch_event_by_slug(slug)

        results = await asyncio.gather(*(one(slug) for slug in slugs))
        return tuple(event for event in results if event is not None)

    async def probe_weather_events(
        self,
        city_slugs: Iterable[str],
        dates: Iterable[date],
        *,
        kinds: Iterable[WeatherKind] = ("highest", "lowest"),
        versions: Iterable[str] = ("v1", "v2"),
        max_concurrency: int = 5,
    ) -> tuple[GammaEvent, ...]:
        """Probe canonical event slugs for explicit city/date pairs.

        This is the completeness path: tag listings can omit valid events.
        V2 slugs use the ``polyv2-`` prefix and are probed alongside v1.
        """
        slugs = [
            weather_event_slug(kind, city_slug, target_date, version=version)
            for version in dict.fromkeys(versions)
            for city_slug in city_slugs
            for target_date in dates
            for kind in kinds
        ]
        events = await self.fetch_events_by_slugs(
            list(dict.fromkeys(slugs)),
            max_concurrency=max_concurrency,
        )
        return tuple(event for event in events if is_weather_event(event))

    async def fetch_weather_events(
        self,
        *,
        active: bool = True,
        closed: bool = False,
        limit: int = 100,
        offset: int = 0,
        paginate: bool = True,
        max_pages: int = 30,
        versions: Iterable[str] = ("v1", "v2"),
    ) -> tuple[GammaEvent, ...]:
        """Fetch active weather events across both protocol versions.

        The default is dual-read: during the v1→v2 migration the same city/date
        can exist in either protocol, and a v1-only query silently loses the
        new markets. Callers that need a specific protocol can pass
        ``versions=("v1",)`` or ``versions=("v2",)``.
        """
        events: list[GammaEvent] = []
        for version in dict.fromkeys(versions):
            if paginate and offset == 0:
                page = await self.fetch_all_events(
                    active=active,
                    closed=closed,
                    page_size=limit,
                    max_pages=max_pages,
                    version=version,
                )
            else:
                page = await self.fetch_events(
                    active=active,
                    closed=closed,
                    limit=limit,
                    offset=offset,
                    version=version,
                )
            events.extend(page)

        deduped: list[GammaEvent] = []
        seen: set[str] = set()
        for event in events:
            key = event.event_id or event.slug or ""
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            deduped.append(event)
        return tuple(event for event in deduped if is_weather_event(event))
