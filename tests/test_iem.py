from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from polyweather.data.iem import IemAsosClient, IemError, parse_asos_csv


def test_parse_asos_csv_maps_icao_and_types() -> None:
    text = (
        "station,valid,metar\n"
        'LAX,2026-11-08 00:53,"KLAX 080053Z 25012KT 10SM CLR 24/16 A2999 RMK AO2 T02390156"\n'
        'LAX,2026-11-08 01:00,"SPECI KLAX 080100Z 25012KT 10SM CLR 18/10 A2999 RMK AO2 T01780100"\n'
        'ZZZ,2026-11-08 01:00,"KZZZ 080100Z 00000KT 10SM CLR 20/10 A2999"\n'
        "LAX,2026-11-08 02:00,\n"
    )
    reports = parse_asos_csv(text, station_icaos=("KLAX",))
    assert len(reports) == 2
    first, second = reports
    assert first.station_icao == "KLAX"
    assert first.observed_at_utc == datetime(2026, 11, 8, 0, 53, tzinfo=UTC)
    assert first.report_type == "routine"
    assert first.temp_c == Decimal("23.9")
    assert first.source == "iem_asos"
    assert second.report_type == "speci"
    assert second.temp_c == Decimal("17.8")


def test_parse_asos_csv_uses_requested_type_when_prefix_omitted() -> None:
    text = (
        "station,valid,metar\n"
        'SEA,2026-11-08 04:48,"KSEA 080448Z 11003KT 9SM FEW002 06/04 A3020 RMK AO2"\n'
    )
    reports = parse_asos_csv(
        text,
        station_icaos=("KSEA",),
        report_type_override="speci",
    )
    assert len(reports) == 1
    assert reports[0].report_type == "speci"


async def test_fetch_metars_queries_types_separately() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        report_type = request.url.params.get("report_type")
        seen.append(report_type)
        if report_type == "3":
            text = (
                "station,valid,metar\n"
                'SEA,2026-11-08 00:53,"KSEA 080053Z 25012KT 10SM CLR 24/16 '
                'A2999 RMK AO2 T02390156"\n'
            )
        else:
            text = (
                "station,valid,metar\n"
                'SEA,2026-11-08 04:48,"KSEA 080448Z 11003KT 9SM FEW002 06/04 '
                'A3020 RMK AO2"\n'
            )
        return httpx.Response(200, text=text)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://iem.test") as http:
        client = IemAsosClient(http=http, request_delay=0)
        reports = await client.fetch_metars(
            ("KSEA",),
            start=datetime(2026, 11, 8, tzinfo=UTC),
            end=datetime(2026, 11, 9, tzinfo=UTC),
            report_types=(3, 4),
        )

    assert seen == ["3", "4"]
    assert [(report.report_type, report.temp_c) for report in reports] == [
        ("routine", Decimal("23.9")),
        ("speci", Decimal("6")),
    ]


def test_parse_asos_csv_rejects_unknown_header() -> None:
    with pytest.raises(IemError):
        parse_asos_csv("station,time\nLAX,2026-11-08\n", station_icaos=("KLAX",))
