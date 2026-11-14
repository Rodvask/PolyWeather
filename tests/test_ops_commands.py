"""Tests for child-command construction without credentials in argv."""

from __future__ import annotations

from datetime import date

from scripts.shadow_scheduler import _cycle_command


def test_scheduler_cycle_command_does_not_expose_dsn() -> None:
    command = _cycle_command(
        target_date=date(2026, 11, 11),
        horizon=2,
        statistics="highest",
    )
    assert "--dsn" not in command
    assert all("postgresql://" not in part for part in command)
    assert "--calibration-candidates" in command
