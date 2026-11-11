"""Tests for the official NWS CLI parser and client."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from polyweather.data.nws_cli import (
    NwsCliClient,
    NwsCliError,
    parse_cli_date,
    parse_cli_period,
    parse_cli_product,
    parse_cli_temperatures,
)

CLI_LAX = """
000
CDUS46 KLOX 100940
CLILAX

CLIMATE REPORT
NATIONAL WEATHER SERVICE LOS ANGELES/OXNARD
140 AM PST TUE NOV 10 2026

...................................

...THE LOS ANGELES INTL AIRPORT CA CLIMATE SUMMARY FOR NOVEMBER 9 2026...

CLIMATE NORMAL PERIOD: 1991 TO 2020
CLIMATE RECORD PERIOD: 1944 TO 2026

WEATHER ITEM   OBSERVED TIME   RECORD YEAR NORMAL DEPARTURE LAST
                VALUE (LST)  VALUE       VALUE  FROM      YEAR
                                                  NORMAL
...................................................................
TEMPERATURE (F)
 YESTERDAY
  MAXIMUM         86  11:38 AM  95 1956  72  14  68
  MINIMUM         64   3:46 AM  42 1945  55   9  59
  AVERAGE         75              64  11  64
PRECIPITATION (IN)
  YESTERDAY        0.00          1.31 1982  0.03 -0.03  0.00
"""

CLI_LAX_PRELIMINARY = CLI_LAX.replace(
    "...THE LOS ANGELES INTL AIRPORT CA CLIMATE SUMMARY FOR NOVEMBER 9 2026...",
    "...THE LOS ANGELES INTL AIRPORT CA CLIMATE SUMMARY FOR NOVEMBER 9 2026...\n"
    "VALID TODAY AS OF 0500 PM LOCAL TIME.",
).replace("TEMPERATURE (F)\n YESTERDAY", "TEMPERATURE (F)\n TODAY")


def _payload(
    *,
    product_id: str,
    issued: str,
    text: str = CLI_LAX,
    product_code: str = "CLI",
) -> dict[str, object]:
    return {
        "id": product_id,
        "issuanceTime": issued,
        "issuingOffice": "KLOX",
        "productCode": product_code,
        "productText": text,
    }


def test_parse_cli_date_and_temperatures() -> None:
    assert parse_cli_date(CLI_LAX) == date(2026, 11, 9)
    assert parse_cli_period(CLI_LAX) == "YESTERDAY"
    assert parse_cli_period(CLI_LAX_PRELIMINARY) == "TODAY"
    assert parse_cli_temperatures(CLI_LAX) == (Decimal("86"), Decimal("64"))


def test_parse_cli_product() -> None:
    product = parse_cli_product(
        _payload(product_id="abc", issued="2026-11-10T09:40:00+00:00"),
        location="LAX",
    )
    assert product.product_id == "abc"
    assert product.location == "LAX"
    assert product.date_local == date(2026, 11, 9)
    assert product.high_f == Decimal("86")
    assert product.low_f == Decimal("64")


def test_parse_cli_product_handles_missing_values() -> None:
    text = CLI_LAX.replace("MAXIMUM         86", "MAXIMUM          M")
    high, low = parse_cli_temperatures(text)
    assert high is None
    assert low == Decimal("64")


def test_parse_cli_product_rejects_wrong_code() -> None:
    with pytest.raises(NwsCliError):
        parse_cli_product(
            _payload(
                product_id="abc",
                issued="2026-11-10T09:40:00+00:00",
                product_code="AFD",
            ),
            location="LAX",
        )


def test_parse_cli_product_rejects_preliminary_report() -> None:
    with pytest.raises(NwsCliError, match="not final"):
        parse_cli_product(
            _payload(
                product_id="prelim",
                issued="2026-11-10T02:40:00+00:00",
                text=CLI_LAX_PRELIMINARY,
            ),
            location="LAX",
        )


async def test_fetch_latest_selects_requested_date() -> None:
    requested: list[str] = []
    texts = {
        "new": CLI_LAX,
        "old": CLI_LAX.replace("NOVEMBER 9 2026", "NOVEMBER 8 2026"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/products/types/CLI/locations/LAX":
            return httpx.Response(
                200,
                json={
                    "@graph": [
                        {
                            "id": "new",
                            "issuanceTime": "2026-11-10T09:40:00+00:00",
                        },
                        {
                            "id": "old",
                            "issuanceTime": "2026-11-09T09:40:00+00:00",
                        },
                    ]
                },
            )
        product_id = request.url.path.rsplit("/", 1)[-1]
        if product_id == "new":
            return httpx.Response(
                200,
                json=_payload(
                    product_id="new",
                    issued="2026-11-10T09:40:00+00:00",
                ),
            )
        return httpx.Response(
            200,
            json=_payload(
                product_id="old",
                issued="2026-11-09T09:40:00+00:00",
                text=texts["old"],
            ),
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://nws.test") as http:
        client = NwsCliClient(http=http, request_delay=0)
        product = await client.fetch_latest("LAX", target_date=date(2026, 11, 8))

    assert product.product_id == "old"
    assert product.date_local == date(2026, 11, 8)
    assert requested == [
        "/products/types/CLI/locations/LAX",
        "/products/new",
        "/products/old",
    ]


async def test_fetch_latest_skips_preliminary_and_falls_back_to_final() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/products/types/CLI/locations/LAX":
            return httpx.Response(
                200,
                json={
                    "@graph": [
                        {
                            "id": "prelim",
                            "issuanceTime": "2026-11-10T02:40:00+00:00",
                        },
                        {
                            "id": "final-old",
                            "issuanceTime": "2026-11-09T09:40:00+00:00",
                        },
                    ]
                },
            )
        product_id = request.url.path.rsplit("/", 1)[-1]
        if product_id == "prelim":
            return httpx.Response(
                200,
                json=_payload(
                    product_id="prelim",
                    issued="2026-11-10T02:40:00+00:00",
                    text=CLI_LAX_PRELIMINARY,
                ),
            )
        return httpx.Response(
            200,
            json=_payload(
                product_id="final-old",
                issued="2026-11-09T09:40:00+00:00",
                text=CLI_LAX.replace("NOVEMBER 9 2026", "NOVEMBER 8 2026"),
            ),
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://nws.test") as http:
        client = NwsCliClient(http=http, request_delay=0)
        product = await client.fetch_latest("LAX")

    assert product.product_id == "final-old"
    assert product.date_local == date(2026, 11, 8)
