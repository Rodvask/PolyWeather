"""Alert formatting, deduplication, and generic webhook delivery.

Alerts are intentionally transport-neutral: the payload includes ``text`` for
Slack-compatible endpoints and ``content`` for Discord-compatible endpoints.
Unknown keys are ignored by both. Delivery is best-effort; a webhook failure is
reported to the caller but never changes the health verdict.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from polyweather.ops.health import HealthIssue

log = logging.getLogger("polyweather.alerts")


@dataclass(frozen=True, slots=True)
class AlertDecision:
    send: bool
    recovered: bool
    signature: str
    reason: str


@dataclass(frozen=True, slots=True)
class AlertResult:
    sent: bool
    recovered: bool
    reason: str


def _signature(issues: Iterable[HealthIssue]) -> str:
    """Stable signature; volatile ages/messages are deliberately excluded."""
    pairs = sorted({(issue.source, issue.severity) for issue in issues})
    return "|".join(f"{source}:{severity}" for source, severity in pairs)


def decide_alert(
    issues: Iterable[HealthIssue],
    *,
    previous: dict[str, Any] | None,
    now: datetime,
    cooldown_s: float,
) -> AlertDecision:
    """Decide whether this health snapshot should be delivered.

    The same set of source/severity pairs is reminded at most once per
    ``cooldown_s``. A transition from issues to healthy produces one recovery
    notification.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    issue_list = list(issues)
    signature = _signature(issue_list)
    had_issues = bool(issue_list)
    previous_had_issues = bool(previous and previous.get("had_issues"))
    previous_signature = str(previous.get("signature", "")) if previous else ""
    last_sent_raw = previous.get("last_sent_at") if previous else None
    last_sent: datetime | None = None
    if isinstance(last_sent_raw, str):
        try:
            last_sent = datetime.fromisoformat(last_sent_raw)
            if last_sent.tzinfo is None:
                last_sent = last_sent.replace(tzinfo=UTC)
        except ValueError:
            last_sent = None

    if not had_issues:
        if previous_had_issues:
            return AlertDecision(True, True, signature, "recovered")
        return AlertDecision(False, False, signature, "healthy")

    if previous_signature == signature and last_sent is not None:
        elapsed = (now.astimezone(UTC) - last_sent.astimezone(UTC)).total_seconds()
        if elapsed < cooldown_s:
            return AlertDecision(False, False, signature, "cooldown")
    reason = "new" if previous_signature != signature else "reminder"
    return AlertDecision(True, False, signature, reason)


def format_alert(
    issues: Iterable[HealthIssue],
    *,
    now: datetime,
    recovered: bool = False,
) -> dict[str, object]:
    """Build one payload accepted by Slack-like and Discord-like webhooks."""
    issue_list = list(issues)
    title = "PolyWeather: health recovered" if recovered else "PolyWeather: health alert"
    lines = [title]
    if recovered:
        lines.append("All monitored sources are fresh again.")
    elif not issue_list:
        lines.append("No issues.")
    else:
        for issue in issue_list:
            lines.append(f"[{issue.severity.upper()}] {issue.source}: {issue.message}")
    text = "\n".join(lines)
    return {
        "text": text,
        "content": text,
        "ok": not issue_list,
        "generated_at": now.astimezone(UTC).isoformat(),
        "issues": [
            {
                "source": issue.source,
                "severity": issue.severity,
                "message": issue.message,
                "age_s": issue.age_s,
            }
            for issue in issue_list
        ],
    }


def send_webhook(url: str, payload: dict[str, object], *, timeout: float = 10.0) -> int:
    """POST JSON to ``url`` and return the HTTP status.

    Raises ``ValueError`` for non-HTTP(S) URLs and ``RuntimeError`` for network
    or non-2xx responses. Callers decide whether delivery failure is fatal.
    """
    if not url.startswith(("http://", "https://")):
        raise ValueError("webhook URL must start with http:// or https://")
    body = json.dumps(payload, sort_keys=True).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "PolyWeather/0.1 healthcheck",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            response.read(4096)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"webhook returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"webhook delivery failed: {exc}") from exc
    if not 200 <= status < 300:
        raise RuntimeError(f"webhook returned HTTP {status}")
    return status


def load_state(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning("cannot read alert state %s: %s", path, exc)
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        log.warning("invalid alert state %s; starting fresh", path)
        return None
    return value if isinstance(value, dict) else None


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def maybe_send_alert(
    issues: Iterable[HealthIssue],
    *,
    now: datetime,
    webhook_url: str,
    state_path: Path,
    cooldown_s: float,
    timeout: float = 10.0,
) -> AlertResult:
    """Apply deduplication and deliver one alert if due."""
    if not webhook_url:
        return AlertResult(False, False, "no webhook configured")
    issue_list = list(issues)
    previous = load_state(state_path)
    decision = decide_alert(issue_list, previous=previous, now=now, cooldown_s=cooldown_s)
    if not decision.send:
        return AlertResult(False, decision.recovered, decision.reason)
    payload = format_alert(issue_list, now=now, recovered=decision.recovered)
    send_webhook(webhook_url, payload, timeout=timeout)
    save_state(
        state_path,
        {
            "signature": decision.signature,
            "had_issues": bool(issue_list),
            "last_sent_at": now.astimezone(UTC).isoformat(),
        },
    )
    return AlertResult(True, decision.recovered, decision.reason)
