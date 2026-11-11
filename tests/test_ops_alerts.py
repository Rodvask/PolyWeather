"""Tests for health alert formatting, deduplication, and delivery."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from polyweather.ops.alerts import (
    decide_alert,
    format_alert,
    load_state,
    maybe_send_alert,
    save_state,
    send_webhook,
)
from polyweather.ops.health import HealthIssue

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
CRITICAL = HealthIssue("clob", "critical", "age=601s > max=600s", age_s=601)
WARNING = HealthIssue("labels_iem", "warning", "status=degraded")


def _state(*, signature: str = "", had_issues: bool = False, sent_at: datetime | None = None):
    return {
        "signature": signature,
        "had_issues": had_issues,
        "last_sent_at": sent_at.isoformat() if sent_at is not None else None,
    }


def test_new_issue_is_sent() -> None:
    decision = decide_alert([CRITICAL], previous=None, now=NOW, cooldown_s=900)
    assert decision.send
    assert not decision.recovered
    assert decision.reason == "new"
    assert decision.signature == "clob:critical"


def test_same_issue_within_cooldown_is_suppressed() -> None:
    previous = _state(
        signature="clob:critical",
        had_issues=True,
        sent_at=NOW - timedelta(minutes=5),
    )
    decision = decide_alert([CRITICAL], previous=previous, now=NOW, cooldown_s=900)
    assert not decision.send
    assert decision.reason == "cooldown"


def test_same_issue_after_cooldown_is_reminded() -> None:
    previous = _state(
        signature="clob:critical",
        had_issues=True,
        sent_at=NOW - timedelta(minutes=16),
    )
    decision = decide_alert([CRITICAL], previous=previous, now=NOW, cooldown_s=900)
    assert decision.send
    assert decision.reason == "reminder"


def test_changed_severity_is_sent_immediately() -> None:
    previous = _state(
        signature="clob:warning",
        had_issues=True,
        sent_at=NOW - timedelta(seconds=5),
    )
    decision = decide_alert([CRITICAL], previous=previous, now=NOW, cooldown_s=900)
    assert decision.send
    assert decision.reason == "new"


def test_recovery_is_sent_exactly_once() -> None:
    previous = _state(
        signature="clob:critical",
        had_issues=True,
        sent_at=NOW - timedelta(minutes=1),
    )
    recovered = decide_alert([], previous=previous, now=NOW, cooldown_s=900)
    assert recovered.send
    assert recovered.recovered
    assert recovered.reason == "recovered"

    healthy_again = decide_alert(
        [],
        previous=_state(signature="", had_issues=False, sent_at=NOW),
        now=NOW + timedelta(minutes=1),
        cooldown_s=900,
    )
    assert not healthy_again.send
    assert healthy_again.reason == "healthy"


def test_age_changes_do_not_break_deduplication() -> None:
    older = HealthIssue("clob", "critical", "age=700s > max=600s", age_s=700)
    previous = _state(
        signature="clob:critical",
        had_issues=True,
        sent_at=NOW - timedelta(minutes=1),
    )
    decision = decide_alert([older], previous=previous, now=NOW, cooldown_s=900)
    assert not decision.send


def test_format_alert_contains_slack_and_discord_fields() -> None:
    payload = format_alert([CRITICAL, WARNING], now=NOW)
    assert "PolyWeather: health alert" in str(payload["text"])
    assert payload["text"] == payload["content"]
    assert payload["ok"] is False
    assert len(payload["issues"]) == 2  # type: ignore[arg-type]
    assert "generated_at" in payload


def test_format_recovery_has_no_issues() -> None:
    payload = format_alert([], now=NOW, recovered=True)
    assert "recovered" in str(payload["text"])
    assert payload["ok"] is True
    assert payload["issues"] == []


def test_state_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "alert.json"
    state = _state(signature="clob:critical", had_issues=True, sent_at=NOW)
    save_state(path, state)
    assert load_state(path) == state
    assert path.read_text(encoding="utf-8").endswith("\n")


def test_no_webhook_is_a_noop(tmp_path: Path) -> None:
    result = maybe_send_alert(
        [CRITICAL],
        now=NOW,
        webhook_url="",
        state_path=tmp_path / "alert.json",
        cooldown_s=900,
    )
    assert not result.sent
    assert not result.recovered
    assert not (tmp_path / "alert.json").exists()


def test_webhook_sends_json_to_local_server() -> None:
    received: list[dict[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            received.append(json.loads(self.rfile.read(length)))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/hook"
        status = send_webhook(url, format_alert([CRITICAL], now=NOW), timeout=2)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert status == 204
    assert received[0]["ok"] is False
    assert "PolyWeather: health alert" in str(received[0]["text"])


def test_webhook_rejects_non_http_url() -> None:
    with pytest.raises(ValueError):
        send_webhook("file:///tmp/alert", {"text": "x"})
