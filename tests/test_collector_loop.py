"""Tests for collector-loop command construction."""

from __future__ import annotations

from scripts.collector_loop import _commands


def _build(**overrides: object):
    values: dict[str, object] = {
        "book_interval": 300.0,
        "metar_interval": 600.0,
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
    assert [job.interval_s for job in jobs] == [300.0, 600.0, 21_600.0, 21_600.0]
    assert all(job.command[0].endswith("python") or "python" in job.command[0] for job in jobs)
    # Credentials travel via DATABASE_URL in the child environment, never argv.
    assert all("--dsn" not in job.command for job in jobs)


def test_skips_requested_jobs() -> None:
    jobs = _build(skip_books=True, skip_forecasts=True)
    assert [job.name for job in jobs] == ["metar", "cli"]


def test_no_jobs_when_all_disabled() -> None:
    assert (
        _build(skip_books=True, skip_metar=True, skip_forecasts=True, skip_cli=True) == []
    )
