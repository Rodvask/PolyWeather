"""Iowa Environmental Mesonet ASOS archive client."""

from __future__ import annotations

import asyncio
import csv
import io
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import httpx

from polyweather.data.metar import MetarReport
from polyweather.domain.settlement import parse_metar


class IemError(RuntimeError):
    """Raised when the IEM ASOS response is unusable."""


REPORT_TYPE_OVERRIDES = {3: "routine", 4: "speci"}


def _as_utc(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def parse_asos_csv(
    text: str,
    *,
    station_icaos: Iterable[str],
    source: str = "iem_asos",
    report_type_override: str | None = None,
) -> tuple[MetarReport, ...]:
    """Parse IEM's ``onlycomma`` ASOS export.

    IEM returns three-letter station identifiers (``LAX``) for US ASOS
    stations, while the domain uses ICAO (``KLAX``). Unknown stations and rows
    without a raw METAR are skipped. Type-4 rows often omit the ``SPECI``
    prefix, so the client must pass ``report_type_override='speci'`` for that
    query instead of inferring the type from the raw text.
    """
    icao_by_code: dict[str, str] = {}
    for icao in station_icaos:
        icao_by_code[icao.upper()] = icao.upper()
        if len(icao) == 4:
            icao_by_code.setdefault(icao[1:].upper(), icao.upper())

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or not {"station", "valid", "metar"} <= set(reader.fieldnames):
        raise IemError(f"unexpected IEM CSV header: {reader.fieldnames}")

    reports: list[MetarReport] = []
    for row in reader:
        code = str(row.get("station") or "").strip().upper()
        station_icao = icao_by_code.get(code)
        if station_icao is None:
            continue
        raw = str(row.get("metar") or "").strip()
        if not raw:
            continue
        observed = _as_utc(str(row.get("valid") or ""))
        if observed is None:
            continue
        parsed = parse_metar(raw)
        reports.append(
            MetarReport(
                station_icao=station_icao,
                observed_at_utc=observed,
                report_type=report_type_override or parsed.report_type.value,
                raw=raw,
                temp_c=parsed.temp_c,
                dewpoint_c=parsed.dewpoint_c,
                is_correction=parsed.is_correction,
                source=source,
            )
        )
    reports.sort(key=lambda report: (report.station_icao, report.observed_at_utc, report.raw))
    return tuple(reports)


class IemAsosClient:
    def __init__(
        self,
        base_url: str = "https://mesonet.agron.iastate.edu",
        *,
        timeout: float = 90.0,
        http: httpx.AsyncClient | None = None,
        retries: int = 3,
        retry_delay: float = 2.0,
        request_delay: float = 1.05,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None
        self._retries = retries
        self._retry_delay = retry_delay
        self._request_delay = request_delay

    async def __aenter__(self) -> IemAsosClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def fetch_metars(
        self,
        station_icaos: Iterable[str],
        *,
        start: datetime,
        end: datetime,
        report_types: Iterable[int] = (3, 4),
    ) -> tuple[MetarReport, ...]:
        if self._http is None:
            raise RuntimeError("IemAsosClient must be used as an async context manager")
        start_utc = start if start.tzinfo is not None else start.replace(tzinfo=UTC)
        end_utc = end if end.tzinfo is not None else end.replace(tzinfo=UTC)
        if end_utc <= start_utc:
            raise ValueError("end must be after start")

        stations = tuple(station_icaos)
        report_type_codes = tuple(report_types)
        base_params: list[tuple[str, Any]] = [
            ("data", "metar"),
            ("sts", start_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
            ("ets", end_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
            ("tz", "UTC"),
            ("format", "onlycomma"),
            ("missing", "M"),
            ("trace", "T"),
            ("direct", "no"),
        ]
        base_params.extend(("station", station) for station in stations)

        reports: list[MetarReport] = []
        for index, report_type in enumerate(report_type_codes):
            text = await self._fetch_text(
                [*base_params, ("report_type", str(report_type))],
            )
            reports.extend(
                parse_asos_csv(
                    text,
                    station_icaos=stations,
                    report_type_override=REPORT_TYPE_OVERRIDES.get(report_type),
                )
            )
            if index < len(report_type_codes) - 1:
                await asyncio.sleep(self._request_delay)
        reports.sort(key=lambda report: (report.station_icao, report.observed_at_utc, report.raw))
        return tuple(reports)

    async def _fetch_text(self, params: list[tuple[str, Any]]) -> str:
        if self._http is None:
            raise RuntimeError("IemAsosClient must be used as an async context manager")
        for attempt in range(self._retries + 1):
            try:
                response = await self._http.get("/cgi-bin/request/asos.py", params=params)
            except httpx.TransportError:
                if attempt == self._retries:
                    raise
                await asyncio.sleep(self._retry_delay * (attempt + 1))
                continue
            if response.status_code in (429, 503) and attempt < self._retries:
                await asyncio.sleep(self._retry_delay * (attempt + 1))
                continue
            response.raise_for_status()
            return response.text
        raise AssertionError("unreachable")
