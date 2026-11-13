"""Market catalog: map Gamma weather events to settlement specs and ladders."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from polyweather.data.gamma import GammaEvent, GammaMarket
from polyweather.domain.brackets import bracket_unit_hint, parse_bracket_label
from polyweather.domain.models import (
    Bracket,
    BracketKind,
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
    Venue,
)
from polyweather.domain.slugs import WeatherEventRef, parse_weather_event_slug
from polyweather.domain.stations import StationSpec, get_station, get_station_by_slug_city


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


_NON_BRACKET_LABELS = {
    "official temperature unavailable",
    "temperature unavailable",
}


def _rule_hash(description: str) -> str:
    return hashlib.sha256(description.encode("utf-8")).hexdigest()


def _is_non_bracket_label(label: str) -> bool:
    return label.strip().lower() in _NON_BRACKET_LABELS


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


def _event_reference_date(event: GammaEvent) -> date | None:
    raw = event.raw.get("endDate")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC).date()
    except ValueError:
        return None


def _default_market_unit(event: GammaEvent, station_unit: Unit) -> Unit:
    """Use the ladder's explicit unit for labels that omit it.

    Some markets mix explicit and implicit labels, for example
    ``57 or higher`` next to ``56°F``. A unique explicit unit is the ladder's
    unit; otherwise the station unit remains the fallback.
    """
    hints = {
        hint
        for market in event.markets
        if (hint := bracket_unit_hint(market.label)) is not None
    }
    return hints.pop() if len(hints) == 1 else station_unit


def _modal_width(brackets: tuple[Bracket, ...]) -> Decimal | None:
    widths = Counter(
        bracket.width for bracket in brackets if bracket.width is not None
    )
    return widths.most_common(1)[0][0] if widths else None


def build_event_catalog(event: GammaEvent) -> EventCatalog | None:
    ref = parse_weather_event_slug(
        event.slug,
        reference_date=_event_reference_date(event),
    )
    if ref is None:
        return None
    station = get_station_by_slug_city(ref.city_slug, Venue.POLYMARKET_GLOBAL)
    if station is None:
        return None

    errors: list[str] = []
    settlement_station = resolution_icao(event.raw.get("resolutionSource"))
    if settlement_station:
        resolved = get_station(Venue.POLYMARKET_GLOBAL, settlement_station)
        if resolved is not None and resolved.slug_city == ref.city_slug:
            station = resolved
        elif settlement_station != station.icao:
            errors.append(
                f"resolution station {settlement_station} != catalog station {station.icao}"
            )
    parsed: list[tuple[GammaMarket, Bracket, str]] = []
    fallbacks: tuple[SettlementSource, ...] = ()
    if station.source is SettlementSource.METAR_ROUTINE:
        fallbacks = (SettlementSource.WEATHER_UNDERGROUND,)
    default_unit = _default_market_unit(event, station.unit)

    for market in event.markets:
        if _is_non_bracket_label(market.label):
            # V2 weather events include a separate "Official temperature
            # unavailable" outcome. It is a valid market but not part of the
            # temperature ladder; excluding it keeps the ladder contiguous.
            continue
        if market.version not in {"v1", "v2"}:
            label = market.slug or market.market_id
            errors.append(f"{label}: unsupported version {market.version!r}")
            continue
        try:
            bracket = parse_bracket_label(market.label, default_unit=default_unit)
        except ValueError as exc:
            errors.append(f"{market.slug or market.market_id}: {exc}")
            continue
        if not market.market_id:
            errors.append(f"{market.slug or '?'}: missing market_id")
        if market.yes_token is None:
            errors.append(
                f"{market.slug or market.market_id or '?'}: missing or non-binary Yes/No outcomes",
            )
            continue
        description = market.description or str(event.raw.get("description") or "")
        parsed.append((market, bracket, description))

    brackets = tuple(bracket for _, bracket, _ in parsed)
    units = {bracket.unit for bracket in brackets}
    ladder_unit = next(iter(units)) if len(units) == 1 else station.unit
    expected_width = station.bracket_width
    if len(units) == 1 and ladder_unit is not station.unit:
        # Cross-unit markets (for example London °F labels on a °C station)
        # keep their market-native ladder. Validate the ladder in the unit the
        # venue actually quotes instead of rejecting every bracket.
        expected_width = _modal_width(brackets) or station.bracket_width
    ladder_errors = validate_ladder(brackets, expected_width=expected_width)
    markets = tuple(
        CatalogMarket(
            market=market,
            bracket=bracket,
            spec=SettlementSpec(
                venue=Venue.POLYMARKET_GLOBAL,
                market_id=market.market_id or "",
                station_id=station.station_id,
                date_local=ref.date,
                timezone=station.timezone,
                source=station.source,
                statistic=SettlementStatistic(ref.kind),
                unit=ladder_unit,
                bracket_width=expected_width,
                fallback_sources=fallbacks,
                rule_hash=_rule_hash(description),
            ),
        )
        for market, bracket, description in parsed
    )
    return EventCatalog(
        event=event,
        ref=ref,
        station=station,
        markets=markets,
        errors=tuple(errors) + ladder_errors,
    )


def build_catalogs(events: tuple[GammaEvent, ...]) -> tuple[EventCatalog, ...]:
    catalogs: list[EventCatalog] = []
    for event in events:
        catalog = build_event_catalog(event)
        if catalog is not None:
            catalogs.append(catalog)
    return tuple(catalogs)


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _protocol_preference(catalog: EventCatalog) -> tuple[int, Decimal]:
    """Rank one protocol by open two-sided markets and aggregate liquidity."""
    executable = 0
    liquidity = Decimal(0)
    for item in catalog.markets:
        market = item.market
        if market.closed or not market.accepting_orders:
            continue
        bid = _decimal_or_none(market.raw.get("bestBid"))
        ask = _decimal_or_none(market.raw.get("bestAsk"))
        if bid is None or ask is None or bid >= ask:
            continue
        executable += 1
        liquidity += _decimal_or_none(market.raw.get("liquidityNum")) or Decimal(0)
    return (executable, liquidity)


def _v2_ready(catalog: EventCatalog) -> bool:
    """Require meaningful coverage before abandoning a liquid v1 ladder.

    During seeding V2 may expose one two-sided bracket while the rest of the
    ladder is empty. Switching on that signal would lose the v1 book, so V2
    must cover at least 25% of its markets (minimum two) before it can win.
    """
    executable, _ = _protocol_preference(catalog)
    required = max(2, (len(catalog.markets) + 3) // 4)
    return executable >= required


def select_preferred_catalogs(
    catalogs: Iterable[EventCatalog],
) -> tuple[EventCatalog, ...]:
    """Keep one protocol per station/date/statistic.

    During the migration Gamma can list the same ladder under both CTF v1 and
    Protocol v2. Predicting both would duplicate every bracket and corrupt
    run-level scores, so choose one protocol. V1 remains the fallback until V2
    has enough two-sided coverage; a V2-only ladder is always accepted.
    """
    groups: dict[tuple[str, object, str], list[EventCatalog]] = {}
    for catalog in catalogs:
        key = (catalog.station.station_id, catalog.ref.date, catalog.ref.kind)
        groups.setdefault(key, []).append(catalog)

    selected: dict[tuple[str, object, str], EventCatalog] = {}
    for key, group in groups.items():
        if len(group) == 1:
            selected[key] = group[0]
            continue
        v1 = next((catalog for catalog in group if catalog.ref.version == "v1"), None)
        v2 = next((catalog for catalog in group if catalog.ref.version == "v2"), None)
        if v1 is not None and v2 is not None:
            if _v2_ready(v2) and _protocol_preference(v2) >= _protocol_preference(v1):
                selected[key] = v2
            else:
                selected[key] = v1
            continue
        selected[key] = max(group, key=_protocol_preference)
    return tuple(selected.values())
