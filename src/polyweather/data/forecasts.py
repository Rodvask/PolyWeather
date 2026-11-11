"""Open-Meteo ensemble forecast client and parser."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx


class ForecastError(RuntimeError):
    """Raised when an ensemble response is unusable."""


@dataclass(frozen=True, slots=True)
class ForecastValue:
    variable: str
    member: str
    valid_time: datetime
    value: Decimal
    unit: str


@dataclass(frozen=True, slots=True)
class ForecastRun:
    """One ensemble snapshot.

    ``run_time`` is the model cycle and stays ``None`` when the source does not
    expose it. ``fetched_at`` is the response receipt timestamp; it is never a
    substitute for the model run.
    """

    station_id: str
    model: str
    run_time: datetime | None
    fetched_at: datetime
    latitude: float | None
    longitude: float | None
    elevation: float | None
    source: str
    raw: dict[str, Any]
    values: tuple[ForecastValue, ...]


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _valid_time(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def parse_ensemble(
    payload: dict[str, Any],
    *,
    station_id: str,
    model: str,
    fetched_at: datetime,
    source: str = "open_meteo_ensemble",
    variable: str = "temperature_2m",
) -> ForecastRun:
    """Parse an ensemble payload.

    ``run_time`` remains ``None`` because this endpoint does not expose the
    model cycle; callers must pass the response receipt time as ``fetched_at``.
    """
    hourly = payload.get("hourly")
    if not isinstance(hourly, dict):
        raise ForecastError("ensemble payload has no hourly object")
    times = hourly.get("time")
    if not isinstance(times, list):
        raise ForecastError("ensemble payload has no hourly.time")

    unit = ""
    units = payload.get("hourly_units")
    if isinstance(units, dict):
        unit = str(units.get(variable) or "")

    values: list[ForecastValue] = []
    member_keys = [key for key in hourly if key == variable or key.startswith(f"{variable}_member")]
    for key in member_keys:
        member = "control" if key == variable else key.removeprefix(f"{variable}_")
        series = hourly.get(key)
        if not isinstance(series, list):
            continue
        for raw_time, raw_value in zip(times, series, strict=False):
            valid_time = _valid_time(raw_time)
            if valid_time is None or raw_value is None:
                continue
            try:
                value = Decimal(str(raw_value))
            except (TypeError, ValueError):
                continue
            values.append(
                ForecastValue(
                    variable=variable,
                    member=member,
                    valid_time=valid_time,
                    value=value,
                    unit=unit,
                )
            )

    return ForecastRun(
        station_id=station_id,
        model=model,
        run_time=None,
        fetched_at=fetched_at,
        latitude=_number(payload.get("latitude")),
        longitude=_number(payload.get("longitude")),
        elevation=_number(payload.get("elevation")),
        source=source,
        raw=payload,
        values=tuple(values),
    )


class OpenMeteoEnsembleClient:
    def __init__(
        self,
        base_url: str = "https://ensemble-api.open-meteo.com",
        *,
        timeout: float = 30.0,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None

    async def __aenter__(self) -> OpenMeteoEnsembleClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def fetch(
        self,
        *,
        station_id: str,
        latitude: float,
        longitude: float,
        model: str,
        fetched_at: datetime | None = None,
        forecast_days: int = 3,
        variable: str = "temperature_2m",
    ) -> ForecastRun:
        if self._http is None:
            raise RuntimeError("OpenMeteoEnsembleClient must be used as an async context manager")
        response = await self._http.get(
            "/v1/ensemble",
            params={
                "latitude": latitude,
                "longitude": longitude,
                "hourly": variable,
                "models": model,
                "forecast_days": forecast_days,
                "timezone": "UTC",
            },
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ForecastError(f"unexpected ensemble payload: {type(payload).__name__}")
        return parse_ensemble(
            payload,
            station_id=station_id,
            model=model,
            fetched_at=fetched_at or datetime.now(UTC),
            variable=variable,
        )
