"""Trade notifications to a Slack/Discord-compatible webhook and/or Telegram.

Delivery runs on a background thread so a slow or failing endpoint never
delays a trading cycle; failures are logged and dropped.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass

from polyweather.ops.alerts import send_webhook

LOG = logging.getLogger("polyweather.engine.notify")
TELEGRAM_API = "https://api.telegram.org"


@dataclass(frozen=True, slots=True)
class Fill:
    mode: str
    action: str
    side: str
    city: str
    bracket: str
    target_date: str
    shares: float
    price: float
    prob: float
    reason: str


def format_fill(fill: Fill) -> str:
    amount = fill.shares * fill.price
    head = (
        f"[{fill.mode.upper()}] {fill.action} {fill.side} {fill.city} {fill.bracket} "
        f"({fill.target_date})"
    )
    body = f"{fill.shares:.2f} @ {fill.price:.3f} = ${amount:.2f} · model {fill.prob:.1%}"
    if fill.action == "SELL":
        body += f" · {fill.reason.split(':', 1)[0]}"
    return f"{head}\n{body}"


def format_settlement(
    mode: str, side: str, city: str, bracket: str, target_date: str, won: bool, pnl: float
) -> str:
    result = "WON" if won else "LOST"
    return (
        f"[{mode.upper()}] SETTLED {result} {side} {city} {bracket} ({target_date})\n"
        f"P&L {pnl:+.2f} USDC"
    )


def send_telegram(token: str, chat_id: str, text: str, *, timeout: float = 10.0) -> None:
    body = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/sendMessage",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(4096)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # Never log the URL: it contains the bot token.
        raise RuntimeError(f"telegram delivery failed: {type(exc).__name__}") from None


class Notifier:
    """Queue messages and deliver them from a daemon thread."""

    def __init__(
        self,
        *,
        webhook_url: str | None,
        telegram_token: str | None,
        telegram_chat_id: str | None,
    ) -> None:
        self._webhook_url = webhook_url
        self._telegram = (
            (telegram_token, telegram_chat_id) if telegram_token and telegram_chat_id else None
        )
        self._queue: queue.Queue[str] = queue.Queue(maxsize=500)
        self._thread: threading.Thread | None = None
        if self.enabled:
            self._thread = threading.Thread(target=self._run, name="notifier", daemon=True)
            self._thread.start()

    @property
    def enabled(self) -> bool:
        return bool(self._webhook_url or self._telegram)

    def send(self, text: str) -> None:
        if not self.enabled:
            return
        try:
            self._queue.put_nowait(text)
        except queue.Full:
            LOG.warning("notification queue full; dropping message")

    def _run(self) -> None:
        while True:
            text = self._queue.get()
            if self._webhook_url:
                try:
                    send_webhook(self._webhook_url, {"text": text, "content": text})
                except (RuntimeError, ValueError) as exc:
                    LOG.warning("webhook notification failed: %s", exc)
            if self._telegram:
                try:
                    send_telegram(*self._telegram, text)
                except RuntimeError as exc:
                    LOG.warning("%s", exc)
