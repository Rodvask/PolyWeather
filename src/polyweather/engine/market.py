"""Tradable ladders and executable order books."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import httpx

from polyweather.data.gamma import GammaEvent, GammaMarket
from polyweather.domain.catalog import build_catalogs, select_preferred_catalogs
from polyweather.domain.models import Bracket, SettlementSource, Unit
from polyweather.domain.stations import StationSpec
from polyweather.engine.decide import Book, Level

CLOB_URL = "https://clob.polymarket.com"
BOOKS_BATCH = 50
DEFAULT_FEE_RATE = 0.01


@dataclass(frozen=True, slots=True)
class LadderBracket:
    market_id: str
    condition_id: str | None
    bracket: Bracket
    yes_token: str
    no_token: str
    closed: bool
    accepting_orders: bool
    resolved_yes: bool | None
    # Gamma's nominal endDate: noon UTC of the target date, not when trading stops.
    end_date: datetime | None = None

    @property
    def label(self) -> str:
        return self.bracket.label


@dataclass(frozen=True, slots=True)
class Ladder:
    event_id: str
    slug: str
    station: StationSpec
    target_date: date
    unit: Unit
    fee_rate: float
    brackets: tuple[LadderBracket, ...]

    @property
    def tradable(self) -> bool:
        return any(item.accepting_orders and not item.closed for item in self.brackets)


def _fee_rate(markets: Iterable[GammaMarket]) -> float:
    for market in markets:
        rate = market.fee_schedule.get("rate")
        if rate is not None:
            return float(rate)
    return DEFAULT_FEE_RATE


def market_resolution(market: GammaMarket) -> bool | None:
    """Return whether YES won once Gamma reports a final 1/0 outcome price."""
    if not market.closed or len(market.outcomes) != len(market.outcome_prices):
        return None
    prices = {
        outcome.strip().lower(): price
        for outcome, price in zip(market.outcomes, market.outcome_prices, strict=True)
    }
    yes = prices.get("yes")
    if yes == Decimal(1):
        return True
    if yes == Decimal(0):
        return False
    return None


def ladders_from_events(
    events: Sequence[GammaEvent],
    *,
    stations: frozenset[str] | None = None,
) -> list[Ladder]:
    """Daily-high ladders that settle on routine METARs and parse cleanly.

    ``stations`` optionally restricts to ICAO codes. A ladder with any catalog
    error (unknown settlement station, gaps, non-binary outcomes) is skipped:
    a mis-mapped ladder would price the wrong contract.
    """
    ladders: list[Ladder] = []
    for catalog in select_preferred_catalogs(build_catalogs(tuple(events))):
        if catalog.ref.kind != "highest" or catalog.errors or not catalog.markets:
            continue
        station = catalog.station
        if station.source is not SettlementSource.METAR_ROUTINE:
            continue
        if stations is not None and station.icao not in stations:
            continue
        brackets: list[LadderBracket] = []
        for item in catalog.markets:
            market = item.market
            if market.yes_token is None or market.no_token is None:
                break
            brackets.append(
                LadderBracket(
                    market_id=market.market_id,
                    condition_id=market.condition_id,
                    bracket=item.bracket,
                    yes_token=market.yes_token,
                    no_token=market.no_token,
                    closed=market.closed,
                    accepting_orders=market.accepting_orders,
                    resolved_yes=market_resolution(market),
                    end_date=market.end_date,
                )
            )
        else:
            ladders.append(
                Ladder(
                    event_id=catalog.event.event_id or catalog.event.slug or "",
                    slug=catalog.event.slug or "",
                    station=station,
                    target_date=catalog.ref.date,
                    unit=catalog.markets[0].spec.unit,
                    fee_rate=_fee_rate(item.market for item in catalog.markets),
                    brackets=tuple(brackets),
                )
            )
    return ladders


def _levels(raw: Any, *, descending: bool) -> tuple[Level, ...]:
    levels = []
    for item in raw or ():
        try:
            price = float(item["price"])
            size = float(item["size"])
        except (KeyError, TypeError, ValueError):
            continue
        if size > 0.0 and 0.0 < price < 1.0:
            levels.append(Level(price=price, size=size))
    levels.sort(key=lambda level: level.price, reverse=descending)
    return tuple(levels)


def parse_book(payload: dict[str, Any]) -> Book | None:
    token_id = payload.get("asset_id")
    if not isinstance(token_id, str):
        return None
    try:
        tick = float(payload.get("tick_size") or 0.01)
        min_size = float(payload.get("min_order_size") or 5)
    except (TypeError, ValueError):
        return None
    return Book(
        token_id=token_id,
        bids=_levels(payload.get("bids"), descending=True),
        asks=_levels(payload.get("asks"), descending=False),
        tick_size=tick,
        min_order_size=min_size,
    )


async def fetch_books(http: httpx.AsyncClient, token_ids: Iterable[str]) -> dict[str, Book]:
    """Fetch full books for ``token_ids`` through the batch endpoint."""
    tokens = list(dict.fromkeys(token_ids))
    books: dict[str, Book] = {}
    for start in range(0, len(tokens), BOOKS_BATCH):
        chunk = tokens[start : start + BOOKS_BATCH]
        response = await http.post(
            f"{CLOB_URL}/books",
            json=[{"token_id": token} for token in chunk],
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError(f"unexpected /books payload: {type(payload).__name__}")
        for item in payload:
            if isinstance(item, dict) and (book := parse_book(item)) is not None:
                books[book.token_id] = book
    return books
