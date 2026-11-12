from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from scripts.leakage_audit import audit_timing, target_day_end_utc


def _as_of(target: date, hour: int, timezone: str) -> datetime:
    return datetime.combine(target, time(hour=hour), tzinfo=ZoneInfo(timezone)).astimezone(UTC)


def test_target_day_end_uses_station_local_midnight() -> None:
    end = target_day_end_utc(date(2026, 11, 11), "America/Los_Angeles")
    assert end == datetime(2026, 11, 12, 8, tzinfo=UTC)


def test_audit_accepts_point_in_time_run() -> None:
    target = date(2026, 11, 11)
    as_of = _as_of(target, 16, "America/Los_Angeles")
    assert (
        audit_timing(
            run_id=1,
            as_of=as_of,
            data_cutoff=target.replace(day=10),
            target_date=target,
            config={
                "mode": "nowcast",
                "as_of": as_of.isoformat(),
                "data_cutoff": "2026-11-10",
                "cutoff_hour": 15,
            },
            station_timezones=("America/Los_Angeles",),
            market_quote_times=(as_of.replace(minute=0),),
        )
        == ()
    )


def test_audit_flags_future_data_and_post_close_run() -> None:
    target = date(2026, 11, 11)
    as_of = datetime(2026, 11, 12, 9, tzinfo=UTC)
    violations = audit_timing(
        run_id=2,
        as_of=as_of,
        data_cutoff=target,
        target_date=target,
        config={
            "mode": "nowcast",
            "as_of": "2026-11-12T08:00:00+00:00",
            "data_cutoff": "2026-11-11",
            "cutoff_hour": 15,
        },
        station_timezones=("America/Los_Angeles",),
        market_quote_times=(as_of.replace(minute=0),),
        shadow_quote_times=(as_of.replace(minute=0),),
    )
    checks = {violation.check for violation in violations}
    assert checks == {
        "data_cutoff_not_before_target",
        "config_as_of_mismatch",
        "prediction_after_target_day",
    }


def test_audit_flags_nowcast_before_cutoff() -> None:
    target = date(2026, 7, 15)
    as_of = _as_of(target, 14, "America/Los_Angeles")
    violations = audit_timing(
        run_id=3,
        as_of=as_of,
        data_cutoff=target.replace(day=14),
        target_date=target,
        config={
            "mode": "nowcast",
            "as_of": as_of.isoformat(),
            "data_cutoff": "2026-07-14",
            "cutoff_hour": 15,
        },
        station_timezones=("America/Los_Angeles",),
    )
    assert [violation.check for violation in violations] == ["nowcast_before_cutoff"]


def test_audit_flags_data_cutoff_after_as_of() -> None:
    target = date(2026, 11, 11)
    as_of = _as_of(target - timedelta(days=1), 10, "America/New_York")
    violations = audit_timing(
        run_id=4,
        as_of=as_of,
        data_cutoff=target,
        target_date=target,
        config={"as_of": as_of.isoformat(), "data_cutoff": "2026-11-11"},
        station_timezones=("America/New_York",),
    )
    assert [violation.check for violation in violations] == [
        "data_cutoff_not_before_target",
        "data_cutoff_after_as_of",
    ]
