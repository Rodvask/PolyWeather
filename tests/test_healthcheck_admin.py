from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError

import pytest

from scripts import healthcheck


class _Response:
    status = 200

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Conn:
    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def rollback(self) -> None:
        return None


def _fresh_rows(conn: object) -> tuple[list[healthcheck.HealthRow], dict[str, object]]:
    now = datetime.now(UTC)
    rows = [healthcheck.HealthRow(source, "ok", now) for source in healthcheck.DEFAULT_THRESHOLDS]
    return rows, {}


def _patch_db(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(healthcheck, "connect", lambda dsn: _Conn())
    monkeypatch.setattr(healthcheck, "_read_rows", _fresh_rows)


def test_admin_probe_accepts_200(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(healthcheck, "urlopen", lambda url, timeout: _Response())
    assert healthcheck._check_admin("http://127.0.0.1:8080/healthz", 1.0) is None


def test_admin_probe_reports_http_and_connection_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def http_error(url: str, timeout: float) -> _Response:
        raise HTTPError(url, 503, "unavailable", None, None)

    monkeypatch.setattr(healthcheck, "urlopen", http_error)
    issue = healthcheck._check_admin("http://127.0.0.1:8080/healthz", 1.0)
    assert issue is not None
    assert issue.source == "admin"
    assert "HTTP 503" in issue.message

    def connection_error(url: str, timeout: float) -> _Response:
        raise URLError("refused")

    monkeypatch.setattr(healthcheck, "urlopen", connection_error)
    issue = healthcheck._check_admin("http://127.0.0.1:8080/healthz", 1.0)
    assert issue is not None
    assert "URLError" in issue.message


def test_default_admin_url_when_console_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.setenv("ADMIN_PORT", "9090")
    assert healthcheck._default_admin_url() == ""

    monkeypatch.setenv("ADMIN_ALLOW_ANONYMOUS", "1")
    assert healthcheck._default_admin_url() == "http://127.0.0.1:9090/healthz"

    monkeypatch.delenv("ADMIN_ALLOW_ANONYMOUS")
    monkeypatch.setenv("ADMIN_PASSWORD", "configured")
    assert healthcheck._default_admin_url() == "http://127.0.0.1:9090/healthz"

    monkeypatch.setenv("ADMIN_PORT", "not-a-port")
    assert healthcheck._default_admin_url() == ""


def test_main_marks_admin_failure_as_critical(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_db(monkeypatch)
    monkeypatch.setattr(
        healthcheck,
        "_check_admin",
        lambda url, timeout: healthcheck.HealthIssue("admin", "critical", "down"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "healthcheck",
            "--json",
            "--no-alert",
            "--admin-url",
            "http://127.0.0.1:8080/healthz",
        ],
    )
    assert healthcheck.main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["admin"] == "critical"
    assert payload["issues"][0]["source"] == "admin"


def test_main_can_skip_admin_probe(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_db(monkeypatch)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.setattr(
        healthcheck,
        "_check_admin",
        lambda url, timeout: pytest.fail("admin probe should be skipped"),
    )
    monkeypatch.setattr(sys, "argv", ["healthcheck", "--json", "--no-alert"])
    assert healthcheck.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["admin"] == "disabled"
