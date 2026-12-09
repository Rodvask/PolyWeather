from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from polyweather.admin.app import create_app
from polyweather.admin.config import AdminConfig
from polyweather.admin.store import AdminStore
from polyweather.admin.today import now_minute, observation_series
from polyweather.domain.models import Unit, Venue
from polyweather.domain.stations import get_station, trading_stations
from polyweather.engine.model import ObservationRow
from polyweather.engine.store import EngineStore
from polyweather.storage.postgres import apply_migrations

DSN = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")

# 15 January 2001 at Los Angeles (UTC-8): the local day is 08:00Z..08:00Z.
TARGET = date(2001, 1, 15)
LAX = get_station(Venue.POLYMARKET_GLOBAL, "KLAX")


def _metar(at: datetime, temp_c: str, kind: str = "METAR") -> ObservationRow:
    tenths = round(Decimal(temp_c) * 10)
    whole = int(Decimal(temp_c))
    raw = f"KLAX {at:%d%H%M}Z 00000KT 10SM CLR {whole:02d}/05 A3000 RMK T0{tenths:03d}0050"
    return ObservationRow(at, kind, raw, Decimal(temp_c))


REPORTS = [
    # 23:53 local on the 14th: the previous local day.
    _metar(datetime(2001, 1, 15, 7, 53, tzinfo=UTC), "30.0"),
    _metar(datetime(2001, 1, 15, 14, 53, tzinfo=UTC), "10.0"),
    _metar(datetime(2001, 1, 15, 18, 53, tzinfo=UTC), "15.0"),
    # An off-schedule SPECI never counts for settlement.
    _metar(datetime(2001, 1, 15, 20, 7, tzinfo=UTC), "25.0", kind="SPECI"),
    _metar(datetime(2001, 1, 15, 21, 53, tzinfo=UTC), "18.3"),
]
EXPECTED_POINTS = [
    {"minute": 6 * 60 + 53, "value": 50},
    {"minute": 10 * 60 + 53, "value": 59},
    {"minute": 13 * 60 + 53, "value": 65},
]


def test_observation_series_keeps_routine_reports_of_the_local_day() -> None:
    assert LAX is not None
    points = observation_series(REPORTS, timezone=LAX.timezone, unit=Unit.F, target=TARGET)
    assert points == EXPECTED_POINTS


def test_now_minute_is_local_and_clamped_to_the_target_day() -> None:
    tz = "America/Los_Angeles"
    assert now_minute(datetime(2001, 1, 15, 7, 0, tzinfo=UTC), timezone=tz, target=TARGET) is None
    assert now_minute(datetime(2001, 1, 15, 20, 30, tzinfo=UTC), timezone=tz, target=TARGET) == 750
    assert now_minute(datetime(2001, 1, 16, 9, 0, tzinfo=UTC), timezone=tz, target=TARGET) == 1440


def test_every_trading_station_has_plausible_coordinates() -> None:
    for station in trading_stations():
        assert station.latitude is not None and station.longitude is not None, station.icao
        assert -60 < station.latitude < 72 and -180 <= station.longitude <= 180, station.icao


def _config() -> AdminConfig:
    return AdminConfig(
        dsn="postgresql://unused",
        password=None,
        secret="test-secret-with-enough-entropy",
        host="127.0.0.1",
        port=8080,
        cookie_secure=False,
        session_hours=12,
        allow_anonymous=True,
        api_token=None,
    )


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    assert DSN is not None
    with psycopg.connect(DSN) as connection:
        apply_migrations(connection)
        connection.commit()
        connection.execute("DELETE FROM engine_event_state")
        try:
            yield connection
        finally:
            connection.rollback()


@needs_db
def test_today_context_and_observations_endpoints(conn: psycopg.Connection[Any]) -> None:
    assert LAX is not None
    # The engine's own writer round-trips the outlook JSON and close time.
    EngineStore(conn).upsert_event_state(
        {
            "event_id": "ev-lax",
            "updated_at": datetime(2001, 1, 15, 22, tzinfo=UTC),
            "event_slug": "highest-temperature-in-los-angeles-on-january-15-2001",
            "station_id": LAX.station_id,
            "icao": "KLAX",
            "city": "Los Angeles",
            "target_date": TARGET,
            "unit": "F",
            "local_time": "14:00",
            "max_so_far": 65,
            "current_temp": 65,
            "last_obs_at": datetime(2001, 1, 15, 21, 53, tzinfo=UTC),
            "analog_days": 80,
            "open_tail": 0.05,
            "status": "ok",
            "brackets": [
                {"label": "63°F or below", "market_id": "a", "lower": None, "upper": 63.5},
                {"label": "64-65°F", "market_id": "b", "lower": 63.5, "upper": 65.5},
                {"label": "66°F or higher", "market_id": "c", "lower": 65.5, "upper": None},
            ],
            "outlook": Jsonb({"p10": 65, "p50": 66, "p90": 68}),
            "closes_at": datetime(2001, 1, 16, 8, tzinfo=UTC),
        }
    )
    for row in REPORTS:
        conn.execute(
            """
            INSERT INTO metar_reports (station_icao, observed_at_utc, report_type, raw, temp_c,
                                       is_correction, source, fetched_at, raw_hash)
            VALUES ('KLAX', %s, %s, %s, %s, false, 'test', now(), md5(%s))
            ON CONFLICT DO NOTHING
            """,
            (row.observed_at_utc, row.report_type, row.raw, row.temp_c, row.raw),
        )

    app = create_app(_config(), store_factory=lambda: AdminStore(conn))
    with TestClient(app) as client:
        context = client.get("/api/v1/today").json()
        observations = client.get("/api/v1/events/ev-lax/observations")
        missing = client.get("/api/v1/events/nope/observations")

    assert context["events"]["ev-lax"] == {
        "timezone": "America/Los_Angeles",
        "outlook": {"p10": 65.0, "p50": 66.0, "p90": 68.0},
        "closes_at": "2001-01-16T08:00:00+00:00",
    }
    lax = next(item for item in context["stations"] if item["icao"] == "KLAX")
    assert (lax["lat"], lax["lon"]) == (LAX.latitude, LAX.longitude)

    assert observations.status_code == 200
    payload = observations.json()
    assert payload["points"] == EXPECTED_POINTS
    assert payload["now_minute"] == 1440
    assert payload["bounds"] == [63.5, 65.5]
    assert payload["outlook"] == {"p10": 65.0, "p50": 66.0, "p90": 68.0}
    assert payload["max_so_far"] == 65.0
    assert missing.status_code == 404
