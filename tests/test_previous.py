from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from polyweather.data.previous import (
    PreviousDailyForecast,
    PreviousForecastError,
    parse_previous_daily,
)
from polyweather.domain.models import SettlementStatistic, Venue
from polyweather.domain.stations import require_station
from polyweather.storage.postgres import PostgresStore

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _payload() -> dict:
    start = datetime(2025, 1, 1, 8, tzinfo=UTC)
    times = [(start + timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M") for hour in range(24)]
    values = [12.0] * 24
    values[6] = 10.0  # 14:00Z -> 06:00 local
    values[12] = 20.0  # 20:00Z -> 12:00 local
    values[0] = None
    return {
        "utc_offset_seconds": 0,
        "hourly_units": {"temperature_2m_previous_day1": "°C"},
        "hourly": {
            "time": times,
            "temperature_2m_previous_day1": values,
        },
    }


def test_previous_daily_uses_local_day_max_min() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    values = parse_previous_daily(
        _payload(),
        station=station,
        model="gfs_seamless",
        fetched_at=datetime(2026, 11, 10, tzinfo=UTC),
        leads=(1,),
    )
    assert len(values) == 2
    highest = next(v for v in values if v.statistic is SettlementStatistic.HIGHEST)
    lowest = next(v for v in values if v.statistic is SettlementStatistic.LOWEST)
    assert highest.date_local == date(2025, 1, 1)
    assert highest.value == Decimal("20.0")
    assert highest.hour_count == 23
    assert lowest.value == Decimal("10.0")
    assert highest.unit == "°C"


def test_previous_daily_rejects_missing_hourly() -> None:
    station = require_station(Venue.POLYMARKET_GLOBAL, "KLAX")
    with pytest.raises(PreviousForecastError):
        parse_previous_daily(
            {"hourly": {}},
            station=station,
            model="gfs_seamless",
            fetched_at=datetime(2026, 11, 10, tzinfo=UTC),
            leads=(1,),
        )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_previous_daily_persistence_is_idempotent() -> None:
    assert TEST_DSN is not None
    record = PreviousDailyForecast(
        station_id="polymarket_global:KLAX",
        model="gfs_seamless",
        lead_days=1,
        date_local=date(2099, 1, 1),
        statistic=SettlementStatistic.HIGHEST,
        value=Decimal("20.0"),
        unit="°C",
        hour_count=24,
        source="open_meteo_previous_runs",
        fetched_at=datetime(2026, 11, 10, tzinfo=UTC),
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            assert store.record_previous_daily([record]) == 1
            assert store.record_previous_daily([record]) == 0
            assert store.counts()["previous_daily_forecasts"] >= 1
        finally:
            store.conn.rollback()


def test_previous_filter_drops_issue_dates_not_yet_past() -> None:
    from polyweather.data.previous import valid_previous_forecasts

    base = dict(
        station_id="polymarket_global:KLAX",
        model="gfs_seamless",
        statistic=SettlementStatistic.HIGHEST,
        value=Decimal("20.0"),
        unit="°C",
        hour_count=24,
        source="open_meteo_previous_runs",
        fetched_at=datetime(2026, 11, 10, tzinfo=UTC),
    )
    records = [
        PreviousDailyForecast(lead_days=1, date_local=date(2026, 11, 10), **base),
        PreviousDailyForecast(lead_days=1, date_local=date(2026, 11, 11), **base),
        PreviousDailyForecast(lead_days=7, date_local=date(2026, 11, 16), **base),
        PreviousDailyForecast(lead_days=7, date_local=date(2026, 11, 17), **base),
    ]
    kept = valid_previous_forecasts(records, as_of=date(2026, 11, 10))
    assert [(r.date_local, r.lead_days) for r in kept] == [
        (date(2026, 11, 10), 1),
        (date(2026, 11, 16), 7),
    ]
