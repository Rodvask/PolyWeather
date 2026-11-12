"""Hong Kong Observatory daily maximum/minimum temperature client.

HKO publishes finalized daily values through its Open Data API. The monthly
endpoint can lag the current month, so callers must treat an empty response as
"not published yet", not as an error.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

HKO_OPEN_DATA_URL = "https://data.weather.gov.hk/weatherAPI/opendata/opendata.php"
HKO_DATA_TYPES = ("CLMMAXT", "CLMMINT")


class HKOError(RuntimeError):
    """Raised when HKO returns an unusable response."""


def parse_hko_daily_csv(text: str) -> dict[date, Decimal]:
    """Parse a CLMMAXT/CLMMINT CSV into complete daily values.

    The response starts with title and header rows and ends with legend rows.
    Only rows with completeness ``C`` are accepted; ``***`` and ``#`` are
    skipped so an incomplete current month cannot become a settlement label.
    """
    values: dict[date, Decimal] = {}
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    for row in reader:
        if len(row) < 4:
            continue
        try:
            year = int(row[0].strip())
            month = int(row[1].strip())
            day = int(row[2].strip())
            value = Decimal(row[3].strip())
        except (ValueError, InvalidOperation):
            continue
        completeness = row[4].strip().upper() if len(row) > 4 else ""
        if completeness != "C":
            continue
        try:
            target = date(year, month, day)
        except ValueError:
            continue
        values[target] = value
    return values


async def fetch_hko_daily(
    data_type: str,
    year: int,
    month: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[date, Decimal]:
    """Fetch one month of HKO daily values for ``CLMMAXT`` or ``CLMMINT``."""
    if data_type not in HKO_DATA_TYPES:
        raise ValueError(f"unsupported HKO data type: {data_type!r}")
    if not 1 <= month <= 12:
        raise ValueError("month must be in 1..12")
    params: dict[str, Any] = {
        "dataType": data_type,
        "station": "HKO",
        "year": year,
        "month": month,
        "rformat": "csv",
    }
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=30)
    try:
        response = await http.get(HKO_OPEN_DATA_URL, params=params)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HKOError(f"HKO request failed for {data_type} {year}-{month:02d}: {exc}") from exc
    finally:
        if owns_client:
            await http.aclose()
    text = response.text
    if "valid parameters" in text:
        raise HKOError(f"HKO rejected {data_type} {year}-{month:02d}")
    return parse_hko_daily_csv(text)
