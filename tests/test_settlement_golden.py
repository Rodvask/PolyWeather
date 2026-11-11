from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from polyweather.data.metar import settle_from_raw
from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.models import (
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
    Venue,
)

FIXTURE = Path(__file__).parent / "fixtures" / "metar_eglc_2026-11-09.txt"


def test_london_2026_11_09_matches_official_resolution() -> None:
    labels = [
        "6°C or below",
        "7°C",
        "8°C",
        "9°C",
        "10°C",
        "11°C",
        "12°C",
        "13°C",
        "14°C",
        "15°C",
        "16°C or higher",
    ]
    brackets = tuple(parse_bracket_label(label, default_unit=Unit.C) for label in labels)
    spec = SettlementSpec(
        venue=Venue.POLYMARKET_GLOBAL,
        market_id="6772770",
        station_id="polymarket_global:EGLC",
        date_local=date(2026, 11, 9),
        timezone="Europe/London",
        source=SettlementSource.METAR_ROUTINE,
        statistic=SettlementStatistic.HIGHEST,
        unit=Unit.C,
        bracket_width=Decimal(1),
        fallback_sources=(SettlementSource.WEATHER_UNDERGROUND,),
    )
    raw_reports = tuple(FIXTURE.read_text().splitlines())
    result = settle_from_raw(spec, raw_reports, station_icao="EGLC", brackets=brackets)
    assert result.value == Decimal("10")
    assert result.bracket == "10°C"
    assert result.routine_report_count > 0
