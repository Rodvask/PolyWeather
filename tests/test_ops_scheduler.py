"""Tests for the pure UTC daily scheduler."""

import json
from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

from polyweather.ops.scheduler import missed_daily_run, next_daily_run, parse_daily_time
from scripts import shadow_scheduler


def test_parse_daily_time_is_utc() -> None:
    parsed = parse_daily_time("12:00")
    assert parsed.hour == 12
    assert parsed.minute == 0
    assert parsed.tzinfo is UTC


@pytest.mark.parametrize("value", ["25:00", "12:60", "12:00:30", "12:00+00:00", "noon"])
def test_parse_daily_time_rejects_non_hh_mm(value: str) -> None:
    with pytest.raises(ValueError):
        parse_daily_time(value)


def test_next_daily_run_returns_today_when_still_ahead() -> None:
    now = datetime(2026, 11, 10, 11, 0, tzinfo=UTC)
    assert next_daily_run(now, time(12, 0, tzinfo=UTC)) == datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def test_next_daily_run_rolls_to_tomorrow_at_or_after_time() -> None:
    at = time(12, 0, tzinfo=UTC)
    assert next_daily_run(datetime(2026, 11, 10, 12, 0, tzinfo=UTC), at) == datetime(
        2026, 11, 11, 12, 0, tzinfo=UTC
    )
    assert next_daily_run(datetime(2026, 11, 10, 12, 0, 0, 1, tzinfo=UTC), at) == datetime(
        2026, 11, 11, 12, 0, tzinfo=UTC
    )


def test_next_daily_run_normalizes_other_timezones() -> None:
    now = datetime(2026, 11, 10, 4, 30, tzinfo=timezone(-timedelta(hours=8)))
    assert next_daily_run(now, time(12, 0, tzinfo=UTC)) == datetime(2026, 11, 11, 12, 0, tzinfo=UTC)


def test_next_daily_run_rejects_naive_now() -> None:
    with pytest.raises(ValueError):
        next_daily_run(datetime(2026, 11, 10, 11, 0), time(12, 0, tzinfo=UTC))


def test_next_daily_run_treats_naive_at_as_utc() -> None:
    now = datetime(2026, 11, 10, 11, 0, tzinfo=UTC)
    assert next_daily_run(now, time(12, 0)) == datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def test_execute_records_success_and_releases_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    released: list[object] = []
    health: list[tuple[str, datetime | None]] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: False)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", released.append)
    monkeypatch.setattr(shadow_scheduler, "_run_cycle", lambda **_kwargs: True)
    monkeypatch.setattr(
        shadow_scheduler,
        "_record_health",
        lambda _dsn, *, status, last_ts: health.append((status, last_ts)),
    )

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=date(2026, 11, 10),
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )

    assert released == [lock]
    assert len(health) == 1
    assert health[0][0] == "ok"
    assert health[0][1] is not None


def test_execute_records_error_and_keeps_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    health: list[tuple[str, datetime | None]] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: False)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_run_cycle", lambda **_kwargs: False)
    monkeypatch.setattr(
        shadow_scheduler,
        "_record_health",
        lambda _dsn, *, status, last_ts: health.append((status, last_ts)),
    )

    assert not shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=date(2026, 11, 10),
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )
    assert health == [("error", None)]


def test_execute_skips_health_when_lock_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[object] = []
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: None)
    monkeypatch.setattr(
        shadow_scheduler, "_record_health", lambda *args, **kwargs: called.append(1)
    )

    assert not shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=date(2026, 11, 10),
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )
    assert called == []


def test_missed_daily_run_only_after_schedule() -> None:
    at = time(12, 0, tzinfo=UTC)
    assert not missed_daily_run(datetime(2026, 11, 10, 11, 0, tzinfo=UTC), at, None)
    assert missed_daily_run(datetime(2026, 11, 10, 12, 0, tzinfo=UTC), at, None)


def test_missed_daily_run_suppressed_by_success_today() -> None:
    at = time(12, 0, tzinfo=UTC)
    now = datetime(2026, 11, 10, 13, 0, tzinfo=UTC)
    assert not missed_daily_run(now, at, datetime(2026, 11, 10, 12, 1, tzinfo=UTC))
    assert missed_daily_run(now, at, datetime(2026, 11, 9, 12, 1, tzinfo=UTC))


def test_missed_daily_run_treats_naive_last_success_as_utc() -> None:
    at = time(12, 0, tzinfo=UTC)
    now = datetime(2026, 11, 10, 13, 0, tzinfo=UTC)
    assert not missed_daily_run(now, at, datetime(2026, 11, 10, 12, 1))


def test_execute_skips_when_target_date_already_succeeded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    released: list[object] = []
    health: list[object] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", released.append)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: True)
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **_kwargs: pytest.fail("cycle must not run twice"),
    )
    monkeypatch.setattr(
        shadow_scheduler,
        "_record_health",
        lambda *args, **kwargs: health.append((args, kwargs)),
    )

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=date(2026, 11, 10),
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )
    assert released == [lock]
    assert health == []


def test_execute_force_bypasses_success_check(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[object] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: True)
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **kwargs: called.append(kwargs["target_date"]) or True,
    )
    monkeypatch.setattr(shadow_scheduler, "_record_health", lambda *args, **kwargs: None)

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=date(2026, 11, 10),
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
        force=True,
    )
    assert called == [date(2026, 11, 10)]


def test_repeated_execute_skips_after_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            current = cls(2026, 11, 10, 12, tzinfo=UTC)
            return current if tz is not None else current.replace(tzinfo=None)

    monkeypatch.setattr(shadow_scheduler, "datetime", FrozenDatetime)
    last_success: list[datetime | None] = [None]
    runs: list[date] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_last_success", lambda _dsn: last_success[0])
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **kwargs: runs.append(kwargs["target_date"]) or True,
    )

    def record(_dsn: str, *, status: str, last_ts: datetime | None) -> None:
        assert status == "ok"
        last_success[0] = last_ts

    monkeypatch.setattr(shadow_scheduler, "_record_health", record)
    kwargs = {
        "dsn": "postgresql://unused",
        "target_date": date(2026, 11, 10),
        "horizon": 2,
        "statistics": "highest",
        "cycle_timeout": 1.0,
    }

    assert shadow_scheduler._execute(**kwargs)
    assert shadow_scheduler._execute(**kwargs)
    assert runs == [date(2026, 11, 10)]


def test_execute_skips_when_ensemble_decisions_and_report_exist_today(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    health: list[tuple[str, datetime | None]] = []
    lock = object()
    report = tmp_path / "report.json"
    expected_end = datetime.now(UTC).date() + timedelta(days=1)
    report.write_text(
        json.dumps({"end": expected_end.isoformat()}), encoding="utf-8"
    )
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: False)
    monkeypatch.setattr(shadow_scheduler, "_has_shadow_decisions_on", lambda *_args: True)
    monkeypatch.setattr(shadow_scheduler, "shadow_report_path", lambda *_args: report)
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **_kwargs: pytest.fail("cycle must not run when today's ensemble decisions exist"),
    )
    monkeypatch.setattr(
        shadow_scheduler,
        "_record_health",
        lambda _dsn, *, status, last_ts: health.append((status, last_ts)),
    )

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=None,
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )
    assert len(health) == 1
    assert health[0][0] == "ok"
    assert health[0][1] is not None


def test_execute_runs_when_today_has_runs_but_no_decisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[date] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: False)
    monkeypatch.setattr(
        shadow_scheduler, "_has_shadow_decisions_on", lambda *_args: False
    )
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **kwargs: called.append(kwargs["target_date"]) or True,
    )
    monkeypatch.setattr(shadow_scheduler, "_record_health", lambda *args, **kwargs: None)

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=None,
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )
    assert called == [datetime.now(UTC).date()]


def test_explicit_date_does_not_skip_on_other_decisions_today(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[date] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: False)
    monkeypatch.setattr(shadow_scheduler, "_has_shadow_decisions_on", lambda *_args: True)
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **kwargs: called.append(kwargs["target_date"]) or True,
    )
    monkeypatch.setattr(shadow_scheduler, "_record_health", lambda *args, **kwargs: None)

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=date(2026, 11, 9),
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
    )
    assert called == [date(2026, 11, 9)]


def test_force_bypasses_existing_decisions_today(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[date] = []
    lock = object()
    monkeypatch.setattr(shadow_scheduler, "_acquire_lock", lambda _dsn: lock)
    monkeypatch.setattr(shadow_scheduler, "_release_lock", lambda _conn: None)
    monkeypatch.setattr(shadow_scheduler, "_succeeded_on", lambda *_args: False)
    monkeypatch.setattr(shadow_scheduler, "_has_shadow_decisions_on", lambda *_args: True)
    monkeypatch.setattr(
        shadow_scheduler,
        "_run_cycle",
        lambda **kwargs: called.append(kwargs["target_date"]) or True,
    )
    monkeypatch.setattr(shadow_scheduler, "_record_health", lambda *args, **kwargs: None)

    assert shadow_scheduler._execute(
        dsn="postgresql://unused",
        target_date=None,
        horizon=2,
        statistics="highest",
        cycle_timeout=1.0,
        force=True,
    )
    assert called == [datetime.now(UTC).date()]
