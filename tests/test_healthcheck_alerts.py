"""Tests for healthcheck alert integration paths."""

from __future__ import annotations

import sys

from polyweather.ops.alerts import AlertResult
from scripts import healthcheck


def test_database_failure_emits_synthetic_critical_alert(monkeypatch, capsys) -> None:
    captured: list[tuple[list[object], dict[str, object]]] = []

    class BrokenStore:
        def __init__(self, _dsn: str) -> None:
            raise RuntimeError("database unavailable")

    def fake_alert(issues, **kwargs):
        captured.append((list(issues), kwargs))
        return AlertResult(True, False, "new")

    monkeypatch.setattr(healthcheck, "PostgresStore", BrokenStore)
    monkeypatch.setattr(healthcheck, "maybe_send_alert", fake_alert)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "healthcheck",
            "--webhook-url",
            "https://example.invalid/hook",
            "--alert-state",
            "/tmp/unused-alert-state.json",
        ],
    )

    assert healthcheck.main() == 2
    assert len(captured) == 1
    issue = captured[0][0][0]
    assert issue.source == "database"
    assert issue.severity == "critical"
    assert "cannot read data_health" in issue.message
    stderr = capsys.readouterr().err
    assert "database unavailable" in stderr
    assert "alert: sent (new)" in stderr


def test_database_failure_honors_no_alert(monkeypatch) -> None:
    called = False

    class BrokenStore:
        def __init__(self, _dsn: str) -> None:
            raise RuntimeError("database unavailable")

    def fake_alert(*_args, **_kwargs):
        nonlocal called
        called = True
        return AlertResult(True, False, "new")

    monkeypatch.setattr(healthcheck, "PostgresStore", BrokenStore)
    monkeypatch.setattr(healthcheck, "maybe_send_alert", fake_alert)
    monkeypatch.setattr(sys, "argv", ["healthcheck", "--no-alert"])

    assert healthcheck.main() == 2
    assert called is False
