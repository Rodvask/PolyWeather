from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from polyweather.engine import notify
from polyweather.engine.config import load_config
from polyweather.engine.notify import Fill, Notifier, format_fill, format_settlement


def test_fill_and_settlement_messages() -> None:
    fill = Fill("paper", "SELL", "NO", "Chengdu", "13°C", "2026-12-09", 27.59, 0.04, 0.014,
                "fair_value: bid=0.040 p=0.014 avg=0.040")
    assert format_fill(fill) == (
        "[PAPER] SELL NO Chengdu 13°C (2026-12-09)\n"
        "27.59 @ 0.040 = $1.10 · model 1.4% · fair_value"
    )
    assert format_settlement("live", "YES", "London", "12°C", "2026-12-09", True, 1.234) == (
        "[LIVE] SETTLED WON YES London 12°C (2026-12-09)\nP&L +1.23 USDC"
    )


def test_notification_secrets_never_reach_the_public_config() -> None:
    config = load_config(
        {
            "TRADE_WEBHOOK_URL": "https://discord.com/api/webhooks/1/secret-token",
            "TELEGRAM_BOT_TOKEN": "123:bot-secret",
            "TELEGRAM_CHAT_ID": "42",
        }
    )
    public = json.dumps(config.public())
    assert "secret" not in public
    assert config.public()["notifications"] is True
    assert "secret" not in repr(config)


def test_notifier_delivers_to_the_webhook() -> None:
    received: list[dict[str, object]] = []
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - stdlib hook name
            length = int(self.headers["Content-Length"])
            received.append(json.loads(self.rfile.read(length)))
            self.send_response(204)
            self.end_headers()
            done.set()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        notifier = Notifier(
            webhook_url=f"http://127.0.0.1:{server.server_port}/hook",
            telegram_token=None,
            telegram_chat_id=None,
        )
        notifier.send("hello")
        assert done.wait(5)
    finally:
        server.server_close()
    assert received == [{"text": "hello", "content": "hello"}]


def test_disabled_notifier_is_a_no_op() -> None:
    notifier = Notifier(webhook_url=None, telegram_token="t", telegram_chat_id=None)
    assert not notifier.enabled
    notifier.send("ignored")


def test_telegram_errors_do_not_leak_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notify, "TELEGRAM_API", "http://127.0.0.1:9")
    with pytest.raises(RuntimeError) as excinfo:
        notify.send_telegram("123:bot-secret", "42", "hi", timeout=2)
    assert "secret" not in str(excinfo.value)
