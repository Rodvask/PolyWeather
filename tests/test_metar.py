from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from polyweather.data.metar import MetarClient, observations_for_date, settle_from_raw
from polyweather.domain.models import (
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
    Venue,
)

NYC_SPEC = SettlementSpec(
    venue=Venue.POLYMARKET_GLOBAL,
    market_id="market-1",
    station_id="polymarket_global:KLGA",
    date_local=date(2026, 11, 9),
    timezone="America/New_York",
    source=SettlementSource.METAR_ROUTINE,
    statistic=SettlementStatistic.HIGHEST,
    unit=Unit.F,
    bracket_width=Decimal(2),
)

RAW_REPORTS = (
    "METAR KLGA 092151Z 30010KT 10SM FEW060 15/09 A2994 RMK AO2 T01500090",
    "SPECI KLGA 092300Z 30010KT 10SM FEW060 20/10 A2994 RMK AO2 T02000100",
    "METAR KLGA 092351Z 30017G28KT 10SM FEW060 13/03 A2994 RMK AO2 T01280028",
)


def test_observations_are_limited_to_local_day_and_speci_kept_for_audit() -> None:
    observations = observations_for_date(
        RAW_REPORTS,
        station_icao="KLGA",
        target_date=date(2026, 11, 9),
        timezone="America/New_York",
    )
    assert len(observations) == 3
    assert [obs.observed_at_utc for obs in observations] == [
        datetime(2026, 11, 9, 21, 51, tzinfo=UTC),
        datetime(2026, 11, 9, 23, 0, tzinfo=UTC),
        datetime(2026, 11, 9, 23, 51, tzinfo=UTC),
    ]
    assert observations[1].report_type.value == "speci"


def test_settlement_excludes_speci_for_highest() -> None:
    result = settle_from_raw(
        NYC_SPEC,
        RAW_REPORTS,
        station_icao="KLGA",
    )
    assert result.value == Decimal("59")
    assert result.report_count == 3
    assert result.routine_report_count == 2
    assert result.is_final is False


def test_settlement_uses_min_for_lowest() -> None:
    spec = SettlementSpec(
        venue=Venue.POLYMARKET_GLOBAL,
        market_id="market-2",
        station_id="polymarket_global:KLGA",
        date_local=date(2026, 11, 9),
        timezone="America/New_York",
        source=SettlementSource.METAR_ROUTINE,
        statistic=SettlementStatistic.LOWEST,
        unit=Unit.C,
        bracket_width=Decimal(1),
    )
    result = settle_from_raw(spec, RAW_REPORTS, station_icao="KLGA", is_final=False)
    assert result.value == Decimal("13")
    assert result.is_final is False


def test_unlabelled_report_is_routine() -> None:
    raw = "KLGA 092351Z 30010KT 10SM 13/03 A2994"
    observations = observations_for_date(
        (raw,),
        station_icao="KLGA",
        target_date=date(2026, 11, 9),
        timezone="America/New_York",
    )
    assert len(observations) == 1
    assert observations[0].report_type.value == "routine"


async def test_fetch_raw_uses_awc_archive_parameters() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, text="\n".join(RAW_REPORTS))

    http = httpx.AsyncClient(
        base_url="https://aviationweather.gov",
        transport=httpx.MockTransport(handler),
    )
    client = MetarClient(http=http)
    lines = await client.fetch_raw(
        "KLGA",
        date=datetime(2026, 11, 10, 8, 0, tzinfo=UTC),
        hours=30,
    )
    assert len(lines) == 3
    assert seen[0].params["ids"] == "KLGA"
    assert seen[0].params["format"] == "raw"
    assert seen[0].params["date"] == "2026-11-10T08:00:00Z"
    assert seen[0].params["hours"] == "30"


async def test_fetch_from_url_filters_empty_and_missing_lines() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="\nNo METAR found\n\nMETAR KLGA 092351Z 13/03 A2994\n")

    http = httpx.AsyncClient(
        base_url="https://aviationweather.gov",
        transport=httpx.MockTransport(handler),
    )
    client = MetarClient(http=http)
    lines = await client.fetch_from_url("/api/data/metar?ids=KLGA")
    assert lines == ("METAR KLGA 092351Z 13/03 A2994",)
