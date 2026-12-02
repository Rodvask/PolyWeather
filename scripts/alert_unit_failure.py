#!/usr/bin/env python
"""POST one webhook alert when a systemd unit fails.

The templated ``polyweather-alert@.service`` is installed as the
``OnFailure=`` hook of every PolyWeather unit and passes the failed unit name
(``%i``) as the argument here. Delivery reuses the health alert path in
:mod:`polyweather.ops.alerts`, so a unit failure arrives on the same webhook
with the same Slack/Discord payload and the existing per-source cooldown. Each
unit keeps its own deduplication state, so one failing unit does not hide
another, and a repeated failure of the same unit is reminded at most once per
cooldown.

Exit codes: 0 handled (sent, cooldowned, or no webhook configured), 2 webhook
delivery error, so systemd also shows the alert unit as failed. A delivery
error is either raised by the alert code or reported in its result; both are
fatal here, because an unalerted unit failure is the case this unit exists for.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from polyweather.ops.alerts import maybe_send_alert
from polyweather.ops.health import HealthIssue

DEFAULT_STATE_DIR = Path(os.getenv("ALERT_UNIT_STATE", ".runtime/unit_alerts"))
"""Per-unit deduplication state; one file per failed unit."""

HANDLED_RESULT_REASONS = frozenset({"no webhook configured", "cooldown"})
"""Reasons that mean the alert was handled without a delivery.

``AlertResult`` has no error field, so any other reason from a non-sent result
is a delivery the alert code could not perform and must not exit 0.
"""


def state_path(state_dir: Path, unit: str) -> Path:
    """Return the deduplication state file of ``unit`` inside ``state_dir``."""
    safe = re.sub(r"[^A-Za-z0-9._@-]", "_", unit)
    return state_dir / f"{safe}.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("unit", help="failed unit name (the unit's %%i specifier)")
    parser.add_argument(
        "--webhook-url",
        default=os.getenv("ALERT_WEBHOOK_URL", ""),
        help="POST alerts to this Slack/Discord-compatible webhook (env ALERT_WEBHOOK_URL)",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=DEFAULT_STATE_DIR,
        help=f"per-unit deduplication state (env ALERT_UNIT_STATE, default: {DEFAULT_STATE_DIR})",
    )
    parser.add_argument(
        "--cooldown",
        type=float,
        default=3_600.0,
        help="remind about the same failed unit at most this often (seconds)",
    )
    args = parser.parse_args(argv)
    if args.cooldown < 0:
        print("alert: --cooldown must be non-negative", file=sys.stderr)
        return 2

    issues = [HealthIssue(f"unit:{args.unit}", "critical", "unit failed")]
    try:
        result = maybe_send_alert(
            issues,
            now=datetime.now(UTC),
            webhook_url=args.webhook_url,
            state_path=state_path(args.state_dir, args.unit),
            cooldown_s=args.cooldown,
        )
    except Exception as exc:
        print(f"alert: unit {args.unit} delivery failed: {exc}", file=sys.stderr)
        return 2
    if result.sent:
        print(f"alert: unit {args.unit} sent ({result.reason})", file=sys.stderr)
        return 0
    if result.reason in HANDLED_RESULT_REASONS:
        print(f"alert: unit {args.unit} not sent ({result.reason})", file=sys.stderr)
        return 0
    print(f"alert: unit {args.unit} delivery failed: {result.reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
