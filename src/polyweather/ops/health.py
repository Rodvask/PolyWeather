"""Pure freshness evaluation for operational health checks.

The database stores the timestamp of the last observed record for each source;
this module turns those rows into actionable issues without assuming that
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
    "book_snapshots",
    "market_snapshots",
    "event_snapshots",
)
"""Every table with a scheduled retention run.

One source per table, so one failing pruner cannot hide behind another's
success. The list is the ``RETENTION_SPECS`` names plus the two legacy
pruners (``prune_quote_ticks``, ``prune_wss_book_updates``), which are exactly
the callers of :func:`polyweather.storage.retention.record_prune_health`;
``tests/test_ops_health.py`` pins that. ``data_api_trades``/``data_api_activity``
are absent because they are a permanent research corpus and have no pruner.
"""
DEFAULT_THRESHOLDS: Mapping[str, HealthThreshold] = {
    "clob": HealthThreshold(600, "critical", "CLOB book/market"),
    # Rows are change-gated (no heartbeat), so a quiet market writes nothing.
    # Quotes across ~220 tokens rarely stall 15 min, so that pages; book
    # snapshots can legitimately pause longer and only warn.
    "wss": HealthThreshold(900, "critical", "WebSocket ticks"),
    "wss_book": HealthThreshold(900, "warning", "WebSocket L2 book snapshots"),
    "gamma": HealthThreshold(3_600, "critical", "Gamma catalog"),
    "metar": HealthThreshold(7_200, "critical", "METAR live"),
    "forecasts": HealthThreshold(43_200, "warning", "ensemble forecasts"),
    "prices": HealthThreshold(86_400, "warning", "historical prices"),
    "metar_iem": HealthThreshold(129_600, "warning", "IEM METAR archive"),
    "nws_cli": HealthThreshold(129_600, "warning", "official NWS CLI report"),
    "labels_iem": HealthThreshold(172_800, "warning", "daily labels"),
    "shadow_scheduler": HealthThreshold(93_600, "critical", "shadow scheduler"),
    "nowcast_scheduler": HealthThreshold(93_600, "critical", "nowcast scheduler"),
    "db_backup": HealthThreshold(93_600, "critical", "daily database backup"),
    "forward_audit": HealthThreshold(
        7_200,
        "warning",
        "forward audit",
        optional=True,
    ),
    "forward_score": HealthThreshold(
        93_600,
        "warning",
        "forward score",
        optional=True,
    ),
    "challenger_weekly": HealthThreshold(
        691_200,
        "warning",
        "weekly challenger evaluation",
        optional=True,
    ),
    "drift_snapshot": HealthThreshold(
        129_600,
        "warning",
        "daily drift snapshot",
        optional=True,
    ),
    # One source per pruned table so one failing pruner cannot hide behind
    # another's success; 13 h covers two missed 6 h timer runs.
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
