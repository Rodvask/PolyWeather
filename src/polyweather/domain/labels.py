"""Settlement labels derived from archived METAR observations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from polyweather.domain.models import (
    Bracket,
    MetarObservation,
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
)
from polyweather.domain.settlement import settlement_value
from polyweather.domain.stations import StationSpec


@dataclass(frozen=True, slots=True)
class SettlementLabel:
    station_id: str
    date_local: date
    statistic: SettlementStatistic
    source: SettlementSource
    input_source: str
    value: Decimal
    unit: Unit
    bracket: str
    report_count: int
    routine_report_count: int
    parser_version: str = "metar-v1"


def label_from_reports(
    station: StationSpec,
    target_date: date,
    statistic: SettlementStatistic,
    reports: Iterable[MetarObservation],
    *,
    input_source: str = "iem_asos",
    brackets: Iterable[Bracket] = (),
    parser_version: str = "metar-v1",
) -> SettlementLabel:
    """Build one settlement label from observations already limited to the local day."""
    spec = SettlementSpec(
        venue=station.venue,
        market_id=f"label:{station.station_id}:{target_date.isoformat()}:{statistic.value}",
        station_id=station.station_id,
        date_local=target_date,
        timezone=station.timezone,
        source=station.source,
        statistic=statistic,
        unit=station.unit,
        bracket_width=station.bracket_width,
        fallback_sources=(
            (SettlementSource.WEATHER_UNDERGROUND,)
            if station.source is SettlementSource.METAR_ROUTINE
            else ()
        ),
        parser_version=parser_version,
    )
    result = settlement_value(spec, reports, brackets, is_final=True)
    return SettlementLabel(
        station_id=station.station_id,
        date_local=target_date,
        statistic=statistic,
        source=station.source,
        input_source=input_source,
        value=result.value,
        unit=result.unit,
        bracket=result.bracket,
        report_count=result.report_count,
        routine_report_count=result.routine_report_count,
        parser_version=result.parser_version,
    )
