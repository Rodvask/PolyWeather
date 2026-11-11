"""Open-Meteo previous-runs client and daily aggregation.

The previous-runs endpoint exposes hourly values at fixed lead-time offsets
(``temperature_2m_previous_day1`` … ``_previous_day7``). We reduce them to the
local-day maximum/minimum immediately; storing every hourly member of a
multi-year deterministic backfill would be ~2.5M rows for very little modeling
value.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from polyweather.domain.models import SettlementStatistic
from polyweather.domain.stations import StationSpec


class PreviousForecastError(RuntimeError):
    """Raised when a previous-runs response is unusable."""


@dataclass(frozen=True, slots=True)
class PreviousDailyForecast:
    station_id: str
    model: str
    lead_days: int
    date_local: date
    statistic: SettlementStatistic
    value: Decimal
    unit: str
    hour_count: int
    source: str
    fetched_at: datetime


def _parse_time(raw: Any, offset_seconds: int) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone(timedelta(seconds=offset_seconds)))
    return parsed.astimezone(UTC)


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def parse_previous_daily(
    payload: dict[str, Any],
    *,
    station: StationSpec,
    model: str,
    fetched_at: datetime,
    source: str = "open_meteo_previous_runs",
    variable: str = "temperature_2m",
    leads: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7),
) -> tuple[PreviousDailyForecast, ...]:
    """Aggregate previous-run hourly series to local-day max/min."""
    hourly = payload.get("hourly")
    if not isinstance(hourly, dict):
        raise PreviousForecastError("previous-runs payload has no hourly object")
    times = hourly.get("time")
    if not isinstance(times, list) or not times:
        raise PreviousForecastError("previous-runs payload has no hourly.time")

    offset = payload.get("utc_offset_seconds", 0)
    try:
        offset_seconds = int(offset)
    except (TypeError, ValueError) as exc:
        raise PreviousForecastError("invalid utc_offset_seconds") from exc

    units = payload.get("hourly_units")
    unit = ""
    if isinstance(units, dict):
        unit = str(units.get(f"{variable}_previous_day{leads[0]}") or "")
    if not unit:
        unit = "°C"
    zone = ZoneInfo(station.timezone)

    parsed_times: list[datetime] = []
    local_dates: list[date] = []
    for raw_time in times:
        parsed = _parse_time(raw_time, offset_seconds)
        if parsed is None:
            raise PreviousForecastError(f"invalid hourly.time value: {raw_time!r}")
        parsed_times.append(parsed)
        local_dates.append(parsed.astimezone(zone).date())

    result: list[PreviousDailyForecast] = []
    for lead in leads:
        key = f"{variable}_previous_day{lead}"
        series = hourly.get(key)
        if not isinstance(series, list):
            continue
        grouped: dict[date, list[Decimal]] = defaultdict(list)
        for date_local, raw_value in zip(local_dates, series, strict=False):
            value = _decimal(raw_value)
            if value is not None:
                grouped[date_local].append(value)
        for date_local, values in grouped.items():
            if not values:
                continue
            result.append(
                PreviousDailyForecast(
                    station_id=station.station_id,
                    model=model,
                    lead_days=lead,
                    date_local=date_local,
                    statistic=SettlementStatistic.HIGHEST,
                    value=max(values),
                    unit=unit,
                    hour_count=len(values),
                    source=source,
                    fetched_at=fetched_at,
                )
            )
            result.append(
                PreviousDailyForecast(
                    station_id=station.station_id,
                    model=model,
                    lead_days=lead,
                    date_local=date_local,
                    statistic=SettlementStatistic.LOWEST,
                    value=min(values),
                    unit=unit,
                    hour_count=len(values),
                    source=source,
                    fetched_at=fetched_at,
                )
            )
    return tuple(result)


def valid_previous_forecasts(
    forecasts: Iterable[PreviousDailyForecast],
    *,
    as_of: date,
) -> tuple[PreviousDailyForecast, ...]:
    """Keep only records whose fixed-lead issue date is strictly in the past.

    Open-Meteo returns the current forecast for a ``_previous_dayN`` variable
    when the N-days-earlier run is not yet available. Those rows are
    indistinguishable from valid rows by schema, so a lead is accepted only
    when ``date_local - lead_days < as_of``.
    """
    return tuple(
        forecast
        for forecast in forecasts
        if forecast.date_local - timedelta(days=forecast.lead_days) < as_of
    )


class OpenMeteoPreviousClient:
    def __init__(
        self,
        base_url: str = "https://previous-runs-api.open-meteo.com",
        *,
        timeout: float = 60.0,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None

    async def __aenter__(self) -> OpenMeteoPreviousClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def fetch_daily(
        self,
        *,
        station: StationSpec,
        model: str,
        start_date: date,
        end_date: date,
        fetched_at: datetime | None = None,
        variable: str = "temperature_2m",
        leads: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7),
    ) -> tuple[PreviousDailyForecast, ...]:
        if self._http is None:
            raise RuntimeError(
                "OpenMeteoPreviousClient must be used as an async context manager",
            )
        if not leads:
            raise ValueError("at least one lead time is required")
        hourly = ",".join(f"{variable}_previous_day{lead}" for lead in leads)
        response = await self._http.get(
            "/v1/forecast",
            params={
                "latitude": station.latitude,
                "longitude": station.longitude,
                "hourly": hourly,
                "models": model,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                # UTC avoids DST/offset ambiguity; local-day bucketing happens parser-side.
                "timezone": "UTC",
            },
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise PreviousForecastError(
                f"unexpected previous-runs payload: {type(payload).__name__}",
            )
        return parse_previous_daily(
            payload,
            station=station,
            model=model,
            fetched_at=fetched_at or datetime.now(UTC),
            variable=variable,
            leads=leads,
        )
