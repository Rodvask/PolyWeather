from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from polyweather.data.ensemble import (
    EnsembleForecast,
    ForecastError,
    OpenMeteoEnsembleClient,
    parse_ensemble,
)

PAYLOAD = {
    "hourly_units": {"time": "iso8601", "temperature_2m": "°C"},
    "hourly": {
        "time": ["2026-12-18T00:00", "2026-12-18T01:00"],
        "temperature_2m": [10.5, 11.0],
        "temperature_2m_member01": [10.0, 12.0],
    },
}


def test_parse_ensemble_keeps_control_and_members() -> None:
    fetched = datetime(2026, 12, 18, 0, 15, tzinfo=UTC)
    forecast = parse_ensemble(
        PAYLOAD,
        model="ecmwf_ifs025",
        fetched_at=fetched,
        latitude=1.35,
        longitude=103.99,
    )
    assert forecast.model == "ecmwf_ifs025"
    assert forecast.fetched_at == fetched
    assert forecast.times == (
        datetime(2026, 12, 18, 0, 0, tzinfo=UTC),
        datetime(2026, 12, 18, 1, 0, tzinfo=UTC),
    )
    assert forecast.members == {
        "control": (10.5, 11.0),
        "member01": (10.0, 12.0),
    }


def test_parse_ensemble_rejects_wrong_units_or_misaligned_members() -> None:
    fetched = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
    bad_unit = {
        **PAYLOAD,
        "hourly_units": {"time": "iso8601", "temperature_2m": "°F"},
    }
    with pytest.raises(ForecastError, match="unit"):
        parse_ensemble(
            bad_unit,
            model="ecmwf_ifs025",
            fetched_at=fetched,
            latitude=1.35,
            longitude=103.99,
        )
    short = {
        **PAYLOAD,
        "hourly": {
            **PAYLOAD["hourly"],
            "temperature_2m_member01": [10.0],
        },
    }
    with pytest.raises(ForecastError, match="does not match"):
        parse_ensemble(
            short,
            model="ecmwf_ifs025",
            fetched_at=fetched,
            latitude=1.35,
            longitude=103.99,
        )


def test_storage_round_trip_preserves_times_and_nulls() -> None:
    fetched = datetime(2026, 12, 18, 0, 15, tzinfo=UTC)
    forecast = EnsembleForecast(
        model="ecmwf_ifs025",
        fetched_at=fetched,
        latitude=1.35,
        longitude=103.99,
        times=(datetime(2026, 12, 18, 0, 0, tzinfo=UTC),),
        members={"control": (10.5,), "member01": (None,)},
    )
    times, members = forecast.storage_rows()
    restored = EnsembleForecast.from_storage(
        model=forecast.model,
        fetched_at=fetched,
        latitude=forecast.latitude,
        longitude=forecast.longitude,
        times=times,
        members=members,
    )
    assert restored == forecast


async def test_fetch_requests_ensemble_and_anchors_vintage() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json=PAYLOAD)

    fetched = datetime(2026, 12, 18, 0, 30, tzinfo=UTC)
    http = httpx.AsyncClient(
        base_url="https://ensemble-api.open-meteo.com",
        transport=httpx.MockTransport(handler),
    )
    client = OpenMeteoEnsembleClient(http=http, retries=0)
    forecast = await client.fetch(
        latitude=1.35,
        longitude=103.99,
        model="ecmwf_ifs025",
        forecast_days=2,
        fetched_at=fetched,
    )
    assert forecast.fetched_at == fetched
    assert seen[0].path == "/v1/ensemble"
    assert seen[0].params["hourly"] == "temperature_2m"
    assert seen[0].params["models"] == "ecmwf_ifs025"
    assert seen[0].params["timezone"] == "UTC"
    assert seen[0].params["forecast_days"] == "2"
    assert seen[0].params["past_days"] == "1"
    await http.aclose()
