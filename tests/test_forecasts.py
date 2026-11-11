from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from polyweather.data.forecasts import ForecastError, ForecastRun, ForecastValue, parse_ensemble
from polyweather.storage import forecast_content_hash
from polyweather.storage.postgres import PostgresStore

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def test_parse_ensemble_members_and_times() -> None:
    payload = {
        "latitude": 34.0,
        "longitude": -118.5,
        "elevation": 44.0,
        "hourly_units": {"temperature_2m": "°C"},
        "hourly": {
            "time": ["2026-11-10T00:00", "2026-11-10T01:00"],
            "temperature_2m": [20.0, 21.0],
            "temperature_2m_member01": [19.0, None],
        },
    }
    fetched_at = datetime(2026, 11, 10, 2, 0, tzinfo=UTC)
    run = parse_ensemble(
        payload,
        station_id="polymarket_global:KLAX",
        model="gfs_seamless",
        fetched_at=fetched_at,
    )
    assert run.run_time is None
    assert run.fetched_at == fetched_at
    assert run.latitude == 34.0
    assert run.elevation == 44.0
    assert [(value.member, value.valid_time.hour, value.value) for value in run.values] == [
        ("control", 0, Decimal("20.0")),
        ("control", 1, Decimal("21.0")),
        ("member01", 0, Decimal("19.0")),
    ]
    assert all(value.unit == "°C" for value in run.values)


def test_parse_ensemble_rejects_missing_hourly() -> None:
    with pytest.raises(ForecastError):
        parse_ensemble(
            {},
            station_id="station",
            model="model",
            fetched_at=datetime.now(UTC),
        )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_forecast_runs_dedupe_by_content() -> None:
    assert TEST_DSN is not None
    values = (
        ForecastValue(
            variable="temperature_2m",
            member="control",
            valid_time=datetime(2026, 11, 10, 0, tzinfo=UTC),
            value=Decimal("20.0"),
            unit="°C",
        ),
        ForecastValue(
            variable="temperature_2m",
            member="member01",
            valid_time=datetime(2026, 11, 10, 0, tzinfo=UTC),
            value=Decimal("19.0"),
            unit="°C",
        ),
    )
    run = ForecastRun(
        station_id="test:KTST",
        model="test_model",
        run_time=None,
        fetched_at=datetime(2026, 11, 10, 2, 0, tzinfo=UTC),
        latitude=34.0,
        longitude=-118.5,
        elevation=44.0,
        source="test",
        raw={"hourly": {}},
        values=values,
    )
    assert forecast_content_hash(run)

    with PostgresStore(TEST_DSN) as store:
        try:
            first_id = store.record_forecast(run)
            later = replace(run, fetched_at=datetime(2026, 11, 10, 3, 0, tzinfo=UTC))
            assert store.record_forecast(later) == first_id
            changed = replace(
                run,
                values=(
                    values[0],
                    ForecastValue(
                        variable="temperature_2m",
                        member="member01",
                        valid_time=datetime(2026, 11, 10, 0, tzinfo=UTC),
                        value=Decimal("18.0"),
                        unit="°C",
                    ),
                ),
            )
            assert store.record_forecast(changed) != first_id
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM forecast_runs WHERE station_id = 'test:KTST'"
                ).fetchone()[0]
                == 2
            )
            assert (
                store.conn.execute(
                    "SELECT count(*) FROM forecast_values WHERE run_id = %s",
                    (first_id,),
                ).fetchone()[0]
                == 2
            )
        finally:
            store.conn.rollback()
