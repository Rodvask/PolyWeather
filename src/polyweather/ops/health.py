"""Pure freshness evaluation for operational health checks.

Rows come from ``data_health`` (sources written by the WSS recorder, the IEM
backfill, the backup and the pruners) plus freshness rows the healthcheck
derives directly from ``metar_reports``, ``quote_ticks`` and ``engine_cycles``.
This module turns those rows into actionable issues without assuming that
``lag_s`` (the lag at write time) is current freshness.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True, slots=True)
class HealthRow:
    source: str
    status: str
    last_ts: datetime | None


@dataclass(frozen=True, slots=True)
class HealthThreshold:
    max_age_s: float
    severity: str = "critical"
    description: str = ""
    optional: bool = False


@dataclass(frozen=True, slots=True)
class HealthIssue:
    source: str
    severity: str
    message: str
    age_s: float | None = None


PRUNED_TABLES = (
    "quote_ticks",
    "wss_book_updates",
    "trade_ticks",
)
"""Every table with a scheduled retention run, one health source per table."""

METAR_MAX_AGE_S = 7_200
"""Routine METARs are hourly; two missed reports page."""
QUOTES_MAX_AGE_S = 900
"""Quotes across the tracked ladders rarely stall 15 minutes."""
ENGINE_MAX_AGE_S = 600
"""The engine cycles every minute; ten minutes without a cycle pages."""

DEFAULT_THRESHOLDS: Mapping[str, HealthThreshold] = {
    "wss_quotes": HealthThreshold(QUOTES_MAX_AGE_S, "critical", "WebSocket quotes"),
    # L2 snapshots are change-gated and can legitimately pause longer.
    "wss_book": HealthThreshold(900, "warning", "WebSocket L2 book snapshots"),
    "engine_paper": HealthThreshold(ENGINE_MAX_AGE_S, "critical", "paper engine cycle"),
    "engine_live": HealthThreshold(
        ENGINE_MAX_AGE_S, "critical", "live engine cycle", optional=True
    ),
    "metar_iem": HealthThreshold(129_600, "warning", "IEM METAR archive", optional=True),
    "feed_fmi": HealthThreshold(5_400, "warning", "FMI feed probe", optional=True),
    "feed_jma": HealthThreshold(5_400, "warning", "JMA feed probe", optional=True),
    "feed_nea": HealthThreshold(5_400, "warning", "NEA feed probe", optional=True),
    "db_backup": HealthThreshold(93_600, "critical", "daily database backup"),
    # 13 h covers two missed 6 h timer runs.
    **{
        f"prune_{table}": HealthThreshold(
            46_800, "warning", f"{table} retention run", optional=True
        )
        for table in PRUNED_TABLES
    },
}
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


def evaluate_health(
    rows: Iterable[HealthRow],
    *,
    now: datetime,
    thresholds: Mapping[str, HealthThreshold] = DEFAULT_THRESHOLDS,
    required: Iterable[str] | None = None,
) -> list[HealthIssue]:
    """Return issues for missing, failed, or stale data sources.

    Args:
        rows: Current ``data_health`` rows.
        now: Timezone-aware evaluation time.
        thresholds: Per-source maximum ages and severity.
        required: Sources that must be present; defaults to all non-optional
            threshold sources.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_utc = now.astimezone(UTC)
    by_source = {row.source: row for row in rows}
    required_sources = set(thresholds.keys() if required is None else required)
    issues: list[HealthIssue] = []

    for source in sorted(required_sources):
        if source not in by_source:
            threshold = thresholds.get(source, HealthThreshold(0, "critical"))
            if threshold.optional:
                continue
            issues.append(
                HealthIssue(
                    source=source,
                    severity=threshold.severity,
                    message="no data_health row",
                )
            )

    for source, row in sorted(by_source.items()):
        threshold = thresholds.get(source)
        if row.status != "ok":
            issues.append(
                HealthIssue(
                    source=source,
                    severity="critical" if row.status == "error" else "warning",
                    message=f"status={row.status}",
                )
            )
            continue
        if threshold is None:
            continue
        if row.last_ts is None:
            issues.append(
                HealthIssue(
                    source=source,
                    severity=threshold.severity,
                    message="status=ok without last_ts",
                )
            )
            continue
        last_utc = _utc(row.last_ts)
        age_s = (now_utc - last_utc).total_seconds()
        if age_s < 0:
            issues.append(
                HealthIssue(
                    source=source,
                    severity="warning",
                    message=f"future timestamp ({last_utc.isoformat()})",
                    age_s=age_s,
                )
            )
        elif age_s > threshold.max_age_s:
            issues.append(
                HealthIssue(
                    source=source,
                    severity=threshold.severity,
                    message=(
                        f"{threshold.description or 'freshness'} age={age_s:.0f}s "
                        f"> max={threshold.max_age_s:.0f}s"
                    ),
                    age_s=age_s,
                )
            )

    return sorted(
        issues,
        key=lambda issue: (SEVERITY_ORDER.get(issue.severity, 9), issue.source, issue.message),
    )


def has_critical(issues: Iterable[HealthIssue]) -> bool:
    return any(issue.severity == "critical" for issue in issues)
