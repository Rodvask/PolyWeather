"""Point-in-time Open-Meteo ensemble forecast client.

The ensemble endpoint does not expose the model cycle that produced a payload,
so the conservative point-in-time vintage is the request timestamp
(``fetched_at``). Snapshots are stored with that timestamp and never used
after the decision time they precede. Temperatures are kept in canonical UTC
hours and degrees Celsius; the engine converts forecast changes to the
settlement unit before combining them with observed METARs.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

ENSEMBLE_PATH = "/v1/ensemble"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class ForecastError(RuntimeError):
    """Raised when a forecast source returns an unusable payload."""


def _utc_hour(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ForecastError(f"invalid forecast timestamp: {value!r}")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ForecastError(f"invalid forecast timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _finite_or_none(value: Any, *, key: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ForecastError(f"non-numeric forecast value in {key}: {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ForecastError(f"non-finite forecast value in {key}: {value!r}")
    return number


@dataclass(frozen=True, slots=True)
class EnsembleForecast:
    """One ensemble member snapshot on a UTC hourly grid (temperatures in C)."""

    model: str
    fetched_at: datetime
    latitude: float
    longitude: float
    times: tuple[datetime, ...]
    members: Mapping[str, tuple[float | None, ...]]
    source: str = "open-meteo"

    def storage_rows(self) -> tuple[list[str], dict[str, list[float | None]]]:
        return (
            [at.astimezone(UTC).isoformat() for at in self.times],
            {member: list(values) for member, values in self.members.items()},
        )

    @classmethod
    def from_storage(
        cls,
        *,
        model: str,
        fetched_at: datetime,
        latitude: float,
        longitude: float,
        times: list[str],
        members: Mapping[str, list[float | None]],
        source: str = "open-meteo",
    ) -> EnsembleForecast:
        parsed_times = tuple(_utc_hour(value) for value in times)
        if not parsed_times or any(
            later <= earlier for earlier, later in zip(parsed_times, parsed_times[1:], strict=False)
        ):
            raise ForecastError("stored forecast times must be strictly increasing")
        parsed_members: dict[str, tuple[float | None, ...]] = {}
        for member, values in members.items():
            if len(values) != len(parsed_times):
                raise ForecastError(f"stored forecast member {member!r} has the wrong length")
            parsed_members[member] = tuple(
                _finite_or_none(value, key=member) for value in values
            )
        if not parsed_members:
            raise ForecastError("stored forecast has no members")
        return cls(
            model=model,
            fetched_at=fetched_at.astimezone(UTC),
            latitude=latitude,
            longitude=longitude,
            times=parsed_times,
            members=parsed_members,
            source=source,
        )


def _member_name(key: str) -> str | None:
    if key == "temperature_2m":
        return "control"
    if key.startswith("temperature_2m_member"):
        suffix = key.removeprefix("temperature_2m_member")
        return f"member{suffix}"
    return None


def parse_ensemble(
    payload: Mapping[str, Any],
    *,
    model: str,
    fetched_at: datetime,
    latitude: float,
    longitude: float,
) -> EnsembleForecast:
    """Parse one Open-Meteo ensemble response without inventing missing data."""
    hourly = payload.get("hourly")
    if not isinstance(hourly, Mapping):
        raise ForecastError("forecast payload has no hourly block")
    raw_times = hourly.get("time")
    if not isinstance(raw_times, list) or not raw_times:
        raise ForecastError("forecast payload has no hourly times")
    times = tuple(_utc_hour(value) for value in raw_times)
    if any(later <= earlier for earlier, later in zip(times, times[1:], strict=False)):
        raise ForecastError("forecast times must be strictly increasing")

    units = payload.get("hourly_units")
    if not isinstance(units, Mapping):
        raise ForecastError("forecast payload has no hourly units")
    base_unit = units.get("temperature_2m")
    if base_unit != "°C":
        raise ForecastError(f"forecast temperature unit must be °C, got {base_unit!r}")

    members: dict[str, tuple[float | None, ...]] = {}
    keys = sorted(
        (key for key in hourly if key != "time" and _member_name(key) is not None),
        key=lambda key: (_member_name(key) != "control", key),
    )
    for key in keys:
        member = _member_name(key)
        assert member is not None
        unit = units.get(key, base_unit)
        if unit != "°C":
            raise ForecastError(f"forecast member {member!r} unit must be °C, got {unit!r}")
        raw_values = hourly.get(key)
        if not isinstance(raw_values, list) or len(raw_values) != len(times):
            raise ForecastError(f"forecast member {member!r} does not match hourly times")
        members[member] = tuple(_finite_or_none(value, key=member) for value in raw_values)
    if not members:
        raise ForecastError("forecast payload has no temperature members")
    return EnsembleForecast(
        model=model,
        fetched_at=fetched_at.astimezone(UTC),
        latitude=latitude,
        longitude=longitude,
        times=times,
        members=members,
    )


class OpenMeteoEnsembleClient:
    """Fetch ensemble member temperatures from Open-Meteo's ensemble API."""

    def __init__(
        self,
        base_url: str = "https://ensemble-api.open-meteo.com",
        *,
        timeout: float = 30.0,
        http: httpx.AsyncClient | None = None,
        retries: int = 2,
        retry_delay: float = 2.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http
        self._owns_http = http is None
        self._retries = retries
        self._retry_delay = retry_delay

    async def __aenter__(self) -> OpenMeteoEnsembleClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError("OpenMeteoEnsembleClient must be used as a context manager")
        return self._http

    async def _get(self, url: str, params: Mapping[str, Any]) -> httpx.Response:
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

    async def fetch(
        self,
        *,
        latitude: float,
        longitude: float,
        model: str,
        forecast_days: int = 2,
        fetched_at: datetime | None = None,
    ) -> EnsembleForecast:
        fetched = fetched_at if fetched_at is not None else datetime.now(UTC)
        response = await self._get(
            ENSEMBLE_PATH,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "hourly": "temperature_2m",
                "models": model,
                "forecast_days": forecast_days,
                "past_days": 1,
                "timezone": "UTC",
            },
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ForecastError(f"invalid forecast JSON: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise ForecastError(f"unexpected forecast payload: {type(payload).__name__}")
        return parse_ensemble(
            payload,
            model=model,
            fetched_at=fetched,
            latitude=latitude,
            longitude=longitude,
        )
