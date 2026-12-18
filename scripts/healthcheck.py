#!/usr/bin/env python
"""Check METAR, WSS quote and engine-cycle freshness plus local admin liveness.

Sources:

* ``metar_<ICAO>``: newest ``metar_reports`` row for every station the engine
  is tracking (``engine_event_state`` of today/yesterday, else the trading
  stations).
* ``wss_quotes``: newest ``quote_ticks`` row.
* ``engine_<mode>``: newest ``engine_cycles`` row per mode present; paper is
  required, live is checked once it has run.
* ``data_health`` rows (WSS book, IEM backfill, backup, pruners).

When the admin console is configured to run (``ADMIN_PASSWORD`` or
``ADMIN_ALLOW_ANONYMOUS``), the check also probes its local ``/healthz``;
override the target with ``ADMIN_HEALTH_URL``/``--admin-url`` or skip it with
``--no-admin-check``. Exit codes: 0 healthy (or only warnings without
--strict), 1 unhealthy, 2 DB, configuration, or webhook delivery error. The
database read is read-only; the optional alert deduplication state is written
under ``--alert-state``. This script never contacts venues.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from polyweather.domain.stations import trading_stations
from polyweather.ops.alerts import maybe_send_alert
from polyweather.ops.health import (
    DEFAULT_THRESHOLDS,
    METAR_MAX_AGE_S,
    HealthIssue,
    HealthRow,
    HealthThreshold,
    evaluate_health,
    has_critical,
)
from polyweather.storage import default_dsn
from polyweather.storage.postgres import connect

DEFAULT_DSN = default_dsn()


def _parse_age_overrides(values: list[str]) -> dict[str, HealthThreshold]:
    overrides: dict[str, HealthThreshold] = {}
    for value in values:
        source, separator, raw_seconds = value.partition("=")
        if not separator or not source:
            raise ValueError(f"invalid --max-age {value!r}; expected SOURCE=SECONDS")
        try:
            seconds = float(raw_seconds)
        except ValueError as exc:
            raise ValueError(f"invalid --max-age {value!r}; expected SOURCE=SECONDS") from exc
        if seconds < 0:
            raise ValueError(f"invalid --max-age {value!r}; seconds must be non-negative")
        overrides[source] = HealthThreshold(
            seconds,
            "critical",
            f"override {source}",
        )
    return overrides


def _issue_dict(issue: HealthIssue) -> dict[str, object]:
    return {
        "source": issue.source,
        "severity": issue.severity,
        "message": issue.message,
        "age_s": issue.age_s,
    }


def _tracked_icaos(conn: Any) -> list[str]:
    """Stations of the engine's current events, else every trading station."""
    rows = conn.execute(
        """
        SELECT DISTINCT icao FROM engine_event_state
        WHERE target_date >= current_date - 1
        ORDER BY icao
        """
    ).fetchall()
    if rows:
        return [str(row[0]) for row in rows]
    return sorted({station.icao for station in trading_stations()})


def _read_rows(conn: Any) -> tuple[list[HealthRow], dict[str, HealthThreshold]]:
    """Return ``data_health`` plus derived freshness rows and the METAR thresholds."""
    rows = [
        HealthRow(source=str(source), status=str(status), last_ts=last_ts)
        for source, status, last_ts in conn.execute(
            "SELECT source, status, last_ts FROM data_health ORDER BY source"
        ).fetchall()
    ]
    icaos = _tracked_icaos(conn)
    metar_last = dict(
        conn.execute(
            """
            SELECT s.icao, latest.observed_at_utc
            FROM unnest(%s::text[]) AS s(icao)
            LEFT JOIN LATERAL (
                SELECT observed_at_utc FROM metar_reports
                WHERE station_icao = s.icao
                ORDER BY observed_at_utc DESC
                LIMIT 1
            ) latest ON true
            """,
            (icaos,),
        ).fetchall()
    )
    thresholds: dict[str, HealthThreshold] = {}
    for icao in icaos:
        source = f"metar_{icao}"
        thresholds[source] = HealthThreshold(METAR_MAX_AGE_S, "critical", f"METAR {icao}")
        if metar_last.get(icao) is not None:
            rows.append(HealthRow(source, "ok", metar_last[icao]))
    quote = conn.execute("SELECT max(received_at) FROM quote_ticks").fetchone()
    if quote and quote[0] is not None:
        rows.append(HealthRow("wss_quotes", "ok", quote[0]))
    for mode, finished in conn.execute(
        "SELECT mode, max(finished_at) FROM engine_cycles GROUP BY mode"
    ).fetchall():
        rows.append(HealthRow(f"engine_{mode}", "ok", finished))
        latest = conn.execute(
            """
            SELECT errors FROM engine_cycles
            WHERE mode = %s AND finished_at > started_at
            ORDER BY started_at DESC, cycle_id DESC LIMIT 1
            """,
            (mode,),
        ).fetchone()
        errors = list(latest[0] or []) if latest else []
        if any("entries paused" in str(error) for error in errors):
            rows.append(HealthRow(f"engine_{mode}_entries", "entries paused", finished))
    return rows, thresholds


def _default_admin_url() -> str:
    """Return the admin liveness URL when the console is configured to run."""
    anonymous = os.getenv("ADMIN_ALLOW_ANONYMOUS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not os.getenv("ADMIN_PASSWORD") and not anonymous:
        return ""
    raw_port = os.getenv("ADMIN_PORT", "8080")
    try:
        port = int(raw_port)
    except ValueError:
        return ""
    if not 1 <= port <= 65535:
        return ""
    return f"http://127.0.0.1:{port}/healthz"


def _check_admin(url: str, timeout: float) -> HealthIssue | None:
    """Probe the admin liveness endpoint without leaking its URL or body."""
    try:
        with urlopen(url, timeout=timeout) as response:
            status = response.status
    except HTTPError as exc:
        return HealthIssue("admin", "critical", f"health endpoint returned HTTP {exc.code}")
    except (URLError, OSError, ValueError) as exc:
        return HealthIssue(
            "admin",
            "critical",
            f"health endpoint unreachable ({type(exc).__name__})",
        )
    if status != 200:
        return HealthIssue("admin", "critical", f"health endpoint returned HTTP {status}")
    return None


def _emit_alert(
    issues: list[HealthIssue],
    *,
    webhook_url: str,
    state_path: Path,
    cooldown_s: float,
    now: datetime,
) -> bool:
    """Deliver an alert; return True only if delivery itself failed."""
    try:
        result = maybe_send_alert(
            issues,
            now=now,
            webhook_url=webhook_url,
            state_path=state_path,
            cooldown_s=cooldown_s,
        )
        if result.sent:
            print(f"alert: sent ({result.reason})", file=sys.stderr)
    except Exception as exc:
        print(f"healthcheck: alert delivery failed: {exc}", file=sys.stderr)
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--max-age",
        action="append",
        default=[],
        metavar="SOURCE=SECONDS",
        help="override a source freshness threshold; repeat for multiple sources",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 on warnings as well as critical issues",
    )
    parser.add_argument(
        "--webhook-url",
        default=os.getenv("ALERT_WEBHOOK_URL", ""),
        help="POST alerts to this Slack/Discord-compatible webhook (env ALERT_WEBHOOK_URL)",
    )
    parser.add_argument(
        "--alert-state",
        type=Path,
        default=Path(os.getenv("ALERT_STATE", ".runtime/health_alert.json")),
        help="deduplication state file (env ALERT_STATE)",
    )
    parser.add_argument(
        "--alert-cooldown",
        type=float,
        default=900.0,
        help="repeat the same unresolved alert at most this often (seconds)",
    )
    parser.add_argument(
        "--admin-url",
        default=os.getenv("ADMIN_HEALTH_URL") or None,
        help=(
            "admin liveness URL; defaults to http://127.0.0.1:$ADMIN_PORT/healthz "
            "when ADMIN_PASSWORD or ADMIN_ALLOW_ANONYMOUS is set "
            "(env ADMIN_HEALTH_URL)"
        ),
    )
    parser.add_argument(
        "--admin-timeout",
        type=float,
        default=3.0,
        help="admin liveness timeout in seconds (default: 3)",
    )
    parser.add_argument(
        "--no-admin-check",
        action="store_true",
        help="skip the admin liveness probe",
    )
    parser.add_argument("--no-alert", action="store_true", help="never send a webhook")
    args = parser.parse_args()
    if args.alert_cooldown < 0:
        print("healthcheck: --alert-cooldown must be non-negative", file=sys.stderr)
        return 2
    if args.admin_timeout <= 0:
        print("healthcheck: --admin-timeout must be positive", file=sys.stderr)
        return 2
    try:
        thresholds = {**DEFAULT_THRESHOLDS, **_parse_age_overrides(args.max_age)}
    except ValueError as exc:
        print(f"healthcheck: {exc}", file=sys.stderr)
        return 2
    try:
        with connect(args.dsn) as conn:
            rows, metar_thresholds = _read_rows(conn)
            conn.rollback()
    except Exception as exc:
        print(f"healthcheck: cannot read health sources: {exc}", file=sys.stderr)
        if not args.no_alert:
            _emit_alert(
                [
                    HealthIssue(
                        source="database",
                        severity="critical",
                        message="cannot read health sources",
                    )
                ],
                webhook_url=args.webhook_url,
                state_path=args.alert_state,
                cooldown_s=args.alert_cooldown,
                now=datetime.now(UTC),
            )
        return 2

    now = datetime.now(UTC)
    thresholds = {**thresholds, **metar_thresholds}
    issues = evaluate_health(rows, now=now, thresholds=thresholds)
    admin_url = "" if args.no_admin_check else (args.admin_url or _default_admin_url())
    admin_issue = None
    if admin_url:
        admin_issue = _check_admin(admin_url, args.admin_timeout)
        if admin_issue is not None:
            issues.append(admin_issue)
    failed = has_critical(issues) or (
        args.strict and any(issue.severity == "warning" for issue in issues)
    )
    alert_failed = False
    if not args.no_alert:
        alert_failed = _emit_alert(
            issues,
            webhook_url=args.webhook_url,
            state_path=args.alert_state,
            cooldown_s=args.alert_cooldown,
            now=now,
        )
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not failed,
                    "sources": len(rows),
                    "admin": (
                        "disabled" if not admin_url else ("critical" if admin_issue else "ok")
                    ),
                    "issues": [_issue_dict(issue) for issue in issues],
                },
                indent=2,
                sort_keys=True,
            )
        )
    elif issues:
        for issue in issues:
            print(f"{issue.severity.upper():8} {issue.source:18} {issue.message}")
    else:
        print(f"health: ok ({len(rows)} sources)")
    if failed:
        return 1
    return 2 if alert_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
