"""Domain models for settlement and markets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum


class Venue(StrEnum):
    POLYMARKET_GLOBAL = "polymarket_global"
    POLYMARKET_US = "polymarket_us"


class Unit(StrEnum):
    C = "C"
    F = "F"

    @property
    def symbol(self) -> str:
        return "°C" if self is Unit.C else "°F"


class SettlementSource(StrEnum):
    METAR_ROUTINE = "metar_routine"
    NWS_CLI = "nws_cli"
    HKO = "hko"
    WEATHER_UNDERGROUND = "weather_underground"


class SettlementStatistic(StrEnum):
    HIGHEST = "highest"
    LOWEST = "lowest"


class ReportType(StrEnum):
    ROUTINE = "routine"
    SPECI = "speci"
    UNKNOWN = "unknown"


class BracketKind(StrEnum):
    LOWER_TAIL = "lower_tail"
    CLOSED = "closed"
    UPPER_TAIL = "upper_tail"


@dataclass(frozen=True, slots=True)
class SettlementSpec:
    venue: Venue
    market_id: str
    station_id: str
    date_local: date
    timezone: str
    source: SettlementSource
    statistic: SettlementStatistic
    unit: Unit
    bracket_width: Decimal
    fallback_sources: tuple[SettlementSource, ...] = ()
    parser_version: str = "metar-v1"
    rule_hash: str = ""


@dataclass(frozen=True, slots=True)
class MetarParseResult:
    raw: str
    station_icao: str | None
    report_type: ReportType
    is_correction: bool
    day: int | None
    hour: int | None
    minute: int | None
    temp_c: Decimal | None
    dewpoint_c: Decimal | None
    qnh_hpa: Decimal | None


@dataclass(frozen=True, slots=True)
class MetarObservation:
    raw: str
    station_icao: str | None
    report_type: ReportType
    observed_at_utc: datetime | None
    temp_c: Decimal | None
    dewpoint_c: Decimal | None
    is_correction: bool = False
    source: str = "unknown"
    revision: int = 0


@dataclass(frozen=True, slots=True)
class Bracket:
    label: str
    kind: BracketKind
    low: Decimal | None
    high: Decimal | None
    unit: Unit
    width: Decimal | None = None


@dataclass(frozen=True, slots=True)
class SettlementResult:
    market_id: str
    value: Decimal
    unit: Unit
    bracket: str
    report_count: int
    routine_report_count: int
    parser_version: str
    is_final: bool = False


@dataclass(frozen=True, slots=True)
class QuoteTickRecord:
    token_id: str
    instrument_id: str
    market_id: str | None
    bid_price: Decimal | None
    ask_price: Decimal | None
    bid_size: Decimal | None
    ask_size: Decimal | None
    observed_at: datetime
    received_at: datetime
    source: str = "wss"


@dataclass(frozen=True, slots=True)
class TradeTickRecord:
    token_id: str
    instrument_id: str
    market_id: str | None
    price: Decimal
    size: Decimal
    aggressor_side: str | None
    exchange_trade_id: str | None
    observed_at: datetime
    received_at: datetime
    source: str = "wss"


@dataclass(frozen=True, slots=True)
class WssBookLevel:
    action: str
    side: str | None
    price: str
    size: str
    order_id: int | None = None


@dataclass(frozen=True, slots=True)
class WssBookUpdateRecord:
    token_id: str
    instrument_id: str
    market_id: str | None
    observed_at: datetime
    received_at: datetime
    sequence: int | None = None
    source: str = "wss"
    is_snapshot: bool = False
    levels: tuple[WssBookLevel, ...] = ()
