"""Market catalog: map Gamma weather events to settlement specs and ladders."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal

from polyweather.data.gamma import GammaEvent, GammaMarket
from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.models import (
    Bracket,
    BracketKind,
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Venue,
)
from polyweather.domain.slugs import WeatherEventRef, parse_weather_event_slug
from polyweather.domain.stations import StationSpec, get_station_by_slug_city


@dataclass(frozen=True, slots=True)
class CatalogMarket:
    market: GammaMarket
    bracket: Bracket
    spec: SettlementSpec

    @property
    def yes_token(self) -> str | None:
        return self.market.yes_token

    @property
    def no_token(self) -> str | None:
        return self.market.no_token


@dataclass(frozen=True, slots=True)
class EventCatalog:
    event: GammaEvent
    ref: WeatherEventRef
    station: StationSpec
    markets: tuple[CatalogMarket, ...]
    errors: tuple[str, ...]

    @property
    def brackets(self) -> tuple[Bracket, ...]:
        return tuple(item.bracket for item in self.markets)

    @property
    def resolution_icao(self) -> str | None:
        return resolution_icao(self.event.raw.get("resolutionSource"))


def _rule_hash(description: str) -> str:
    return hashlib.sha256(description.encode("utf-8")).hexdigest()


def resolution_icao(source: object) -> str | None:
    match = re.search(r"(?:site|ids)=([A-Za-z0-9]+)", str(source or ""), re.IGNORECASE)
    return match.group(1).upper() if match else None


def validate_ladder(
    brackets: tuple[Bracket, ...],
    *,
    expected_width: Decimal,
) -> tuple[str, ...]:
    """Validate that a ladder is contiguous, exhaustive, and same-unit."""
    errors: list[str] = []
    if not brackets:
        return ("empty ladder",)

    units = {bracket.unit for bracket in brackets}
    if len(units) != 1:
        errors.append(f"mixed units: {sorted(unit.value for unit in units)}")

    labels = [bracket.label for bracket in brackets]
    if len(set(labels)) != len(labels):
        errors.append("duplicate bracket labels")

    lower = [bracket for bracket in brackets if bracket.kind is BracketKind.LOWER_TAIL]
    upper = [bracket for bracket in brackets if bracket.kind is BracketKind.UPPER_TAIL]
    closed = sorted(
        (bracket for bracket in brackets if bracket.kind is BracketKind.CLOSED),
        key=lambda bracket: (bracket.low is None, bracket.low),
    )

    if len(lower) != 1:
        errors.append(f"expected 1 lower tail, got {len(lower)}")
    if len(upper) != 1:
        errors.append(f"expected 1 upper tail, got {len(upper)}")

    for bracket in closed:
        if bracket.width != expected_width:
            errors.append(f"{bracket.label}: width {bracket.width} != expected {expected_width}")

    if lower and closed and lower[0].high != closed[0].low:
        errors.append(f"gap/overlap between {lower[0].label} and {closed[0].label}")
    if upper and closed and closed[-1].high != upper[0].low:
        errors.append(f"gap/overlap between {closed[-1].label} and {upper[0].label}")

    for left, right in zip(closed, closed[1:], strict=False):
        if left.high != right.low:
            errors.append(f"gap/overlap between {left.label} and {right.label}")

    return tuple(errors)


def build_event_catalog(event: GammaEvent) -> EventCatalog | None:
    ref = parse_weather_event_slug(event.slug)
    if ref is None:
        return None
    station = get_station_by_slug_city(ref.city_slug, Venue.POLYMARKET_GLOBAL)
    if station is None:
        return None

    errors: list[str] = []
    settlement_station = resolution_icao(event.raw.get("resolutionSource"))
    if settlement_station and settlement_station != station.icao:
        errors.append(f"resolution station {settlement_station} != catalog station {station.icao}")
    markets: list[CatalogMarket] = []
    fallbacks: tuple[SettlementSource, ...] = ()
    if station.source is SettlementSource.METAR_ROUTINE:
        fallbacks = (SettlementSource.WEATHER_UNDERGROUND,)

    for market in event.markets:
        try:
            bracket = parse_bracket_label(market.label, default_unit=station.unit)
        except ValueError as exc:
            errors.append(f"{market.slug or market.market_id}: {exc}")
            continue
        if bracket.unit is not station.unit:
            errors.append(
                f"{market.slug or market.market_id}: unit {bracket.unit} != station {station.unit}"
            )
            continue
        if not market.market_id:
            errors.append(f"{market.slug or '?'}: missing market_id")
        if market.yes_token is None:
            errors.append(
                f"{market.slug or market.market_id or '?'}: missing or non-binary Yes/No outcomes",
            )
            continue
        description = market.description or str(event.raw.get("description") or "")
        spec = SettlementSpec(
            venue=Venue.POLYMARKET_GLOBAL,
            market_id=market.market_id,
            station_id=station.station_id,
            date_local=ref.date,
            timezone=station.timezone,
            source=station.source,
            statistic=SettlementStatistic(ref.kind),
            unit=station.unit,
            bracket_width=station.bracket_width,
            fallback_sources=fallbacks,
            rule_hash=_rule_hash(description),
        )
        markets.append(CatalogMarket(market=market, bracket=bracket, spec=spec))

    ladder_errors = validate_ladder(
        tuple(item.bracket for item in markets),
        expected_width=station.bracket_width,
    )
    return EventCatalog(
        event=event,
        ref=ref,
        station=station,
        markets=tuple(markets),
        errors=tuple(errors) + ladder_errors,
    )


def build_catalogs(events: tuple[GammaEvent, ...]) -> tuple[EventCatalog, ...]:
    catalogs: list[EventCatalog] = []
    for event in events:
        catalog = build_event_catalog(event)
        if catalog is not None:
            catalogs.append(catalog)
    return tuple(catalogs)
