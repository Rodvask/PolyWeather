from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from polyweather.data.hko import HKOError, fetch_hko_daily, parse_hko_daily_csv

SAMPLE = """\ufeff"Daily Maximum Temperature"
"Hong Kong Observatory"
年/Year,月/Month,日/Day,數值/Value,"數據完整性/data Completeness"
2026,9,1,31.2,C
2026,9,2,31.5,#
2026,9,3,***,"***"
2026,2,30,20.0,C
2026,9,4,30.8,C
"*** 沒有數據/unavailable"
"C 數據完整/data Complete"
"""


def test_parse_hko_daily_csv_accepts_only_complete_rows() -> None:
    assert parse_hko_daily_csv(SAMPLE) == {
        date(2026, 9, 1): Decimal("31.2"),
        date(2026, 9, 4): Decimal("30.8"),
    }


async def test_fetch_hko_daily_sends_expected_parameters() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        return httpx.Response(200, text=SAMPLE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        values = await fetch_hko_daily("CLMMAXT", 2026, 9, client=client)

    assert values[date(2026, 9, 1)] == Decimal("31.2")
    assert seen == {
        "dataType": "CLMMAXT",
        "station": "HKO",
        "year": "2026",
        "month": "9",
        "rformat": "csv",
    }


async def test_fetch_hko_daily_rejects_unknown_type() -> None:
    with pytest.raises(ValueError):
        await fetch_hko_daily("CLMTEMP", 2026, 9)


async def test_fetch_hko_daily_surfaces_invalid_parameters() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="Please include valid parameters in API request.")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(HKOError):
            await fetch_hko_daily("CLMMAXT", 2026, 9, client=client)
