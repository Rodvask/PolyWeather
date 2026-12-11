"""High-frequency station feeds that may report before the METAR.

The market reprices a bracket within about three minutes of a METAR's
observation time, before the report reaches the public METAR servers. Some
national services publish the same airport's temperature every few minutes;
if those readings arrive before the METAR they are information the model could
use. This module reads them so ``scripts/probe_feeds.py`` can record when each
reading first appears; ``scripts/feed_latency_report.py`` compares that with
the METAR and with the market.

Feeds (no registration needed):

* FMI open data (Finland), Helsinki-Vantaa ``fmisid=100968`` for EFHK: 10-minute
  air temperature.
* JMA AMeDAS (Japan), Haneda ``44166`` for RJTT: 10-minute air temperature.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

FMI_URL = "https://opendata.fmi.fi/wfs"
JMA_URL = "https://www.jma.go.jp/bosai/amedas/data/point/{point}/{block}.json"
JMA_TZ = ZoneInfo("Asia/Tokyo")
_BSWFS = "{http://xml.fmi.fi/schema/wfs/2.0}"


@dataclass(frozen=True, slots=True)
class FeedObservation:
    source: str
    station_icao: str
    observed_at: datetime
    temp_c: float


def parse_fmi(text: str, icao: str) -> list[FeedObservation]:
    """Readings of an FMI ``fmi::observations::weather::simple`` t2m response."""
    out: list[FeedObservation] = []
    for element in ET.fromstring(text).iter(f"{_BSWFS}BsWfsElement"):
        time = element.findtext(f"{_BSWFS}Time")
        value = element.findtext(f"{_BSWFS}ParameterValue")
        if not time or not value or value.strip().lower() == "nan":
            continue
        out.append(
            FeedObservation(
                "fmi", icao, datetime.fromisoformat(time.replace("Z", "+00:00")), float(value)
            )
        )
    return out


def parse_jma(payload: dict[str, Any], icao: str) -> list[FeedObservation]:
    """Readings of one AMeDAS point file; keys are JST ``YYYYmmddHHMMSS``.

    ``temp`` is ``[value, quality]``; quality 0 is a normal reading.
    """
    out: list[FeedObservation] = []
    for key, row in payload.items():
        temp = row.get("temp") if isinstance(row, dict) else None
        if not temp or temp[0] is None or (len(temp) > 1 and temp[1] != 0):
            continue
        local = datetime.strptime(key, "%Y%m%d%H%M%S").replace(tzinfo=JMA_TZ)
        out.append(FeedObservation("jma", icao, local.astimezone(UTC), float(temp[0])))
    return out


def jma_blocks(now: datetime) -> list[str]:
    """The current 3-hour AMeDAS file and the previous one (JST ``YYYYmmdd_HH``)."""
    local = now.astimezone(JMA_TZ)
    start = local.replace(hour=local.hour - local.hour % 3, minute=0, second=0, microsecond=0)
    return [(start - timedelta(hours=3)).strftime("%Y%m%d_%H"), start.strftime("%Y%m%d_%H")]


async def fetch_fmi(
    http: httpx.AsyncClient, now: datetime, *, fmisid: str, icao: str
) -> list[FeedObservation]:
    response = await http.get(
        FMI_URL,
        params={
            "service": "WFS",
            "version": "2.0.0",
            "request": "getFeature",
            "storedquery_id": "fmi::observations::weather::simple",
            "fmisid": fmisid,
            "parameters": "t2m",
            "timestep": "10",
            "starttime": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:00Z"),
        },
    )
    response.raise_for_status()
    return parse_fmi(response.text, icao)


async def fetch_jma(
    http: httpx.AsyncClient, now: datetime, *, point: str, icao: str
) -> list[FeedObservation]:
    out: list[FeedObservation] = []
    for block in jma_blocks(now):
        response = await http.get(JMA_URL.format(point=point, block=block))
        if response.status_code == 404:  # the new block is not published yet
            continue
        response.raise_for_status()
        out.extend(parse_jma(response.json(), icao))
    return out


@dataclass(frozen=True, slots=True)
class Feed:
    source: str
    icao: str
    fetch: Callable[[httpx.AsyncClient, datetime], Awaitable[list[FeedObservation]]]


FEEDS: tuple[Feed, ...] = (
    Feed("fmi", "EFHK", lambda http, now: fetch_fmi(http, now, fmisid="100968", icao="EFHK")),
    Feed("jma", "RJTT", lambda http, now: fetch_jma(http, now, point="44166", icao="RJTT")),
)
