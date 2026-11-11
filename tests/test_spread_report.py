from __future__ import annotations

from datetime import UTC, date, datetime

from scripts.spread_report import _local_dates


def test_local_dates_follow_station_timezone() -> None:
    before_us_midnight = datetime(2026, 11, 11, 2, 45, tzinfo=UTC)
    after_us_midnight = datetime(2026, 11, 11, 13, 0, tzinfo=UTC)

    assert set(_local_dates(before_us_midnight).values()) == {date(2026, 11, 10)}
    assert set(_local_dates(after_us_midnight).values()) == {date(2026, 11, 11)}
