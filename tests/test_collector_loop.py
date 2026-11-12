"""Tests for collector-loop command construction."""

from __future__ import annotations

from scripts.collector_loop import _commands, _next_due


def _build(**overrides: object):
    values: dict[str, object] = {
        "book_interval": 240.0,
        "metar_interval": 60.0,
        "forecast_interval": 21_600.0,
        "cli_interval": 21_600.0,
        "skip_books": False,
        "skip_metar": False,
        "skip_forecasts": False,
        "skip_cli": False,
    }
    values.update(overrides)
    return _commands(**values)  # type: ignore[arg-type]


def test_builds_all_jobs_in_order() -> None:
    jobs = _build()
    assert [job.name for job in jobs] == ["books", "metar", "forecasts", "cli"]
    assert [job.interval_s for job in jobs] == [240.0, 60.0, 21_600.0, 21_600.0]
    assert all(job.command[0].endswith("python") or "python" in job.command[0] for job in jobs)
    assert jobs[0].command[-2:] == ["--kind", "both"]
    # Credentials travel via DATABASE_URL in the child environment, never argv.
    assert all("--dsn" not in job.command for job in jobs)


def test_next_due_keeps_fixed_cadence() -> None:
    # A job that finishes after its start but before the next slot must not drift.
    assert _next_due(100.0, 240.0, 111.6) == 340.0
    # If a job overruns its interval, skip the missed slot rather than burst.
    assert _next_due(100.0, 240.0, 500.0) == 740.0


def test_skips_requested_jobs() -> None:
    jobs = _build(skip_books=True, skip_forecasts=True)
    assert [job.name for job in jobs] == ["metar", "cli"]


def test_no_jobs_when_all_disabled() -> None:
    assert (
        _build(skip_books=True, skip_metar=True, skip_forecasts=True, skip_cli=True) == []
    )
