"""Tests for the systemd ``OnFailure=`` unit alert script."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from polyweather.ops.alerts import AlertResult
from scripts import alert_unit_failure

UNIT = "polyweather-prune.service"


class _Webhook:
    """A local webhook that records every payload it receives."""

    def __init__(self, status: int = 204) -> None:
        self.status = status
        self.received: list[dict[str, object]] = []
        webhook = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                webhook.received.append(json.loads(self.rfile.read(length)))
                self.send_response(webhook.status)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}/hook"

    def __enter__(self) -> _Webhook:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def test_unit_failure_is_posted_through_the_health_webhook(tmp_path: Path) -> None:
    with _Webhook() as webhook:
        code = alert_unit_failure.main(
            [UNIT, "--webhook-url", webhook.url, "--state-dir", str(tmp_path)]
        )

    assert code == 0
    assert len(webhook.received) == 1
    payload = webhook.received[0]
    assert payload["ok"] is False
    assert "failed" in str(payload["text"])
    assert UNIT in str(payload["text"])
    issues = payload["issues"]
    assert isinstance(issues, list)
    assert issues[0]["source"] == f"unit:{UNIT}"
    assert issues[0]["severity"] == "critical"


def test_repeated_failure_of_one_unit_is_cooldowned(tmp_path: Path) -> None:
    args = [UNIT, "--state-dir", str(tmp_path)]
    with _Webhook() as webhook:
        assert alert_unit_failure.main([*args, "--webhook-url", webhook.url]) == 0
        assert alert_unit_failure.main([*args, "--webhook-url", webhook.url]) == 0

    assert len(webhook.received) == 1
    assert (tmp_path / f"{UNIT}.json").exists()


def test_a_different_unit_is_not_hidden_by_another_units_cooldown(tmp_path: Path) -> None:
    with _Webhook() as webhook:
        assert (
            alert_unit_failure.main(
                [UNIT, "--webhook-url", webhook.url, "--state-dir", str(tmp_path)]
            )
            == 0
        )
        assert (
            alert_unit_failure.main(
                [
                    "polyweather-wss.service",
                    "--webhook-url",
                    webhook.url,
                    "--state-dir",
                    str(tmp_path),
                ]
            )
            == 0
        )

    assert len(webhook.received) == 2


def test_no_webhook_is_a_noop(tmp_path: Path) -> None:
    assert alert_unit_failure.main([UNIT, "--webhook-url", "", "--state-dir", str(tmp_path)]) == 0
    assert list(tmp_path.iterdir()) == []


def test_delivery_failure_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken_alert(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("webhook returned HTTP 500")

    monkeypatch.setattr(alert_unit_failure, "maybe_send_alert", broken_alert)

    code = alert_unit_failure.main(
        [UNIT, "--webhook-url", "https://example.invalid/hook", "--state-dir", str(tmp_path)]
    )

    assert code == 2
    assert "webhook returned HTTP 500" in capsys.readouterr().err


def test_a_webhook_error_response_exits_nonzero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _Webhook(status=500) as webhook:
        code = alert_unit_failure.main(
            [UNIT, "--webhook-url", webhook.url, "--state-dir", str(tmp_path)]
        )

    assert code == 2
    assert "webhook returned HTTP 500" in capsys.readouterr().err
    assert len(webhook.received) == 1
    # A failed delivery leaves no deduplication state behind.
    assert list(tmp_path.iterdir()) == []


def test_a_result_reported_delivery_failure_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failure the alert code reports in its result must not exit 0."""

    def failed_alert(*_args: object, **_kwargs: object) -> AlertResult:
        return AlertResult(False, False, "webhook returned HTTP 500")

    monkeypatch.setattr(alert_unit_failure, "maybe_send_alert", failed_alert)

    code = alert_unit_failure.main(
        [UNIT, "--webhook-url", "https://example.invalid/hook", "--state-dir", str(tmp_path)]
    )

    assert code == 2
    assert "webhook returned HTTP 500" in capsys.readouterr().err


def test_state_file_stays_inside_the_state_directory(tmp_path: Path) -> None:
    traversal = alert_unit_failure.state_path(tmp_path, "../../etc/polyweather.service")

    assert traversal.parent == tmp_path
    assert "/" not in traversal.name
    assert alert_unit_failure.state_path(tmp_path, UNIT) != traversal
