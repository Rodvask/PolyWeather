"""Aviation Weather METAR client and point-in-time settlement assembly."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx

from polyweather.domain.models import (
    Bracket,
    MetarObservation,
    SettlementResult,
    SettlementSpec,
)
from polyweather.domain.settlement import (
    metar_utc_datetime,
    parse_metar,
    settlement_value,
)

# Transient AWC responses worth retrying: rate limit and gateway errors.
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class MetarError(RuntimeError):
    """Raised when a METAR source returns an unusable response."""


@dataclass(frozen=True, slots=True)
class MetarReport:
    station_icao: str
    observed_at_utc: datetime
    report_type: str
    raw: str
    temp_c: Decimal | None
    dewpoint_c: Decimal | None
    is_correction: bool
    source: str = "aviationweather"


def _raw_lines(text: str) -> tuple[str, ...]:
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if lowered.startswith("no metar") or lowered.startswith("no data"):
            continue
        lines.append(stripped)
    return tuple(lines)


def observations_for_date(
    raw_reports: Iterable[str],
    *,
    station_icao: str,
    target_date: date,
    timezone: str,
    source: str = "aviationweather",
) -> tuple[MetarObservation, ...]:
    """Parse raw reports and keep those whose local timestamp is ``target_date``."""
    by_timestamp: dict[datetime, MetarObservation] = {}
    for raw in raw_reports:
        parsed = parse_metar(raw)
        if parsed.station_icao is not None and parsed.station_icao != station_icao:
            continue
        observed_at = metar_utc_datetime(parsed, target_date, timezone)
        if observed_at is None:
            continue
        revision = 0
        if observed_at in by_timestamp:
            revision = by_timestamp[observed_at].revision + 1
        by_timestamp[observed_at] = MetarObservation(
            raw=raw,
            station_icao=parsed.station_icao or station_icao,
            report_type=parsed.report_type,
            observed_at_utc=observed_at,
            temp_c=parsed.temp_c,
            dewpoint_c=parsed.dewpoint_c,
            is_correction=parsed.is_correction,
            source=source,
            revision=revision,
        )
    return tuple(by_timestamp[timestamp] for timestamp in sorted(by_timestamp))


def settle_from_raw(
    spec: SettlementSpec,
    raw_reports: Iterable[str],
    *,
    station_icao: str,
    brackets: Iterable[Bracket] = (),
    is_final: bool = False,
) -> SettlementResult:
    observations = observations_for_date(
        raw_reports,
        station_icao=station_icao,
        target_date=spec.date_local,
        timezone=spec.timezone,
        source=spec.source.value,
    )
    return settlement_value(spec, observations, brackets, is_final=is_final)


class MetarClient:
    def __init__(
        self,
        base_url: str = "https://aviationweather.gov",
        *,
        timeout: float = 20.0,
        http: httpx.AsyncClient | None = None,
        retries: int = 3,
        retry_delay: float = 2.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None
        self._retries = retries
        self._retry_delay = retry_delay

    async def __aenter__(self) -> MetarClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError("MetarClient must be used as an async context manager")
        return self._http

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET with linear backoff on transient AWC gateway/rate-limit errors."""
        for attempt in range(self._retries + 1):
            try:
                response = await self._client().get(url, params=params)
            except httpx.TransportError:
                if attempt == self._retries:
                    raise
                await asyncio.sleep(self._retry_delay * (attempt + 1))
                continue
            if response.status_code in RETRY_STATUSES and attempt < self._retries:
                await asyncio.sleep(self._retry_delay * (attempt + 1))
                continue
            response.raise_for_status()
            return response
        raise AssertionError("unreachable")

    async def fetch_raw(
        self,
        ids: str | Iterable[str],
        *,
        date: datetime,
        hours: int = 30,
    ) -> tuple[str, ...]:
        station_ids = ids if isinstance(ids, str) else ",".join(ids)
        when = date if date.tzinfo is not None else date.replace(tzinfo=UTC)
        response = await self._get(
            "/api/data/metar",
            params={
                "ids": station_ids,
                "format": "raw",
                "date": when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "hours": hours,
            },
        )
        return _raw_lines(response.text)

    async def fetch_reports(
        self,
        ids: str | Iterable[str],
        *,
        hours: int = 24,
    ) -> tuple[MetarReport, ...]:
        """Fetch METAR/SPECI rows with observation timestamps from AWC JSON."""
        station_ids = ids if isinstance(ids, str) else ",".join(ids)
        response = await self._get(
            "/api/data/metar",
            params={"ids": station_ids, "format": "json", "hours": hours},
        )
        payload = response.json()
        if not isinstance(payload, list):
            raise MetarError(f"unexpected METAR payload: {type(payload).__name__}")
        reports: list[MetarReport] = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            station = row.get("icaoId")
            raw = row.get("rawOb")
            observed = row.get("obsTime")
            if not isinstance(station, str) or not isinstance(raw, str) or not observed:
                continue
            reports.append(
                MetarReport(
                    station_icao=station,
                    observed_at_utc=datetime.fromtimestamp(int(observed), tz=UTC),
                    report_type=str(row.get("metarType") or "METAR"),
                    raw=raw.strip(),
                    temp_c=Decimal(str(row["temp"])) if row.get("temp") is not None else None,
                    dewpoint_c=Decimal(str(row["dewp"])) if row.get("dewp") is not None else None,
                    is_correction="COR" in raw.split(),
                )
            )
        return tuple(reports)

    async def fetch_from_url(self, url: str) -> tuple[str, ...]:
        response = await self._get(url)
        return _raw_lines(response.text)
