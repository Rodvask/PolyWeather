"""Tests for operational health evaluation."""

import inspect
from datetime import UTC, datetime, timedelta

from polyweather.ops.health import (
    DEFAULT_THRESHOLDS,
    PRUNED_TABLES,
    HealthRow,
    HealthThreshold,
    evaluate_health,
    has_critical,
)
from polyweather.storage.retention import RETENTION_SPECS, prune_health_source

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
THRESHOLDS = {
    "clob": HealthThreshold(120, "critical", "book"),
    "metar": HealthThreshold(3_600, "warning", "METAR"),
    "forecasts": HealthThreshold(43_200, "warning", "forecast"),
    "shadow_scheduler": HealthThreshold(93_600, "critical", "scheduler"),
}


def test_fresh_sources_have_no_issues() -> None:
    rows = [
        HealthRow("clob", "ok", NOW - timedelta(seconds=10)),
        HealthRow("metar", "ok", NOW - timedelta(minutes=30)),
        HealthRow("forecasts", "ok", NOW - timedelta(hours=2)),
        HealthRow("shadow_scheduler", "ok", NOW - timedelta(hours=2)),
    ]
    assert evaluate_health(rows, now=NOW, thresholds=THRESHOLDS) == []


def test_stale_source_uses_threshold_severity() -> None:
    rows = [
        HealthRow("clob", "ok", NOW - timedelta(seconds=121)),
        HealthRow("metar", "ok", NOW - timedelta(hours=2)),
        HealthRow("forecasts", "ok", NOW - timedelta(hours=1)),
        HealthRow("shadow_scheduler", "ok", NOW),
    ]
    issues = evaluate_health(rows, now=NOW, thresholds=THRESHOLDS)
    by_source = {issue.source: issue for issue in issues}
    assert by_source["clob"].severity == "critical"
    assert by_source["metar"].severity == "warning"
    assert by_source["clob"].age_s == 121
    assert has_critical(issues)


def test_nowcast_scheduler_threshold_covers_daily_gap() -> None:
    fresh = [HealthRow("nowcast_scheduler", "ok", NOW - timedelta(hours=25))]
    assert evaluate_health(fresh, now=NOW, required={"nowcast_scheduler"}) == []

    stale = [HealthRow("nowcast_scheduler", "ok", NOW - timedelta(hours=27))]
    issues = evaluate_health(stale, now=NOW, required={"nowcast_scheduler"})
    assert len(issues) == 1
    assert issues[0].source == "nowcast_scheduler"
    assert issues[0].severity == "critical"


def test_missing_required_source_is_critical() -> None:
    rows = [HealthRow("metar", "ok", NOW)]
    issues = evaluate_health(
        rows,
        now=NOW,
        thresholds=THRESHOLDS,
        required={"metar", "shadow_scheduler"},
    )
    assert len(issues) == 1
    assert issues[0].source == "shadow_scheduler"
    assert issues[0].severity == "critical"
    assert "no data_health row" in issues[0].message


def test_degraded_source_is_warning_but_error_is_critical() -> None:
    rows = [
        HealthRow("clob", "degraded", NOW),
        HealthRow("metar", "error", NOW),
    ]
    issues = evaluate_health(
        rows,
        now=NOW,
        thresholds=THRESHOLDS,
        required={"clob", "metar"},
    )
    by_source = {issue.source: issue for issue in issues}
    assert by_source["clob"].severity == "warning"
    assert by_source["metar"].severity == "critical"


def test_ok_without_timestamp_is_an_issue() -> None:
    rows = [HealthRow("clob", "ok", None)]
    issues = evaluate_health(rows, now=NOW, thresholds=THRESHOLDS, required={"clob"})
    assert len(issues) == 1
    assert "without last_ts" in issues[0].message


def test_future_timestamp_is_warning() -> None:
    rows = [HealthRow("metar", "ok", NOW + timedelta(minutes=5))]
    issues = evaluate_health(rows, now=NOW, thresholds=THRESHOLDS, required={"metar"})
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert "future timestamp" in issues[0].message


def test_unknown_source_with_ok_status_is_ignored() -> None:
    rows = [HealthRow("closed_events", "ok", None)]
    assert evaluate_health(rows, now=NOW, thresholds=THRESHOLDS, required=set()) == []


def test_naive_timestamp_is_treated_as_utc() -> None:
    rows = [HealthRow("clob", "ok", datetime(2026, 11, 10, 14, 59))]
    assert evaluate_health(rows, now=NOW, thresholds=THRESHOLDS, required={"clob"}) == []


def test_challenger_weekly_threshold_covers_weekly_gap() -> None:
    threshold = DEFAULT_THRESHOLDS["challenger_weekly"]
    assert threshold.optional
    assert 7 * 86_400 < threshold.max_age_s <= 8 * 86_400
    fresh = [HealthRow("challenger_weekly", "ok", NOW - timedelta(days=7))]
    assert evaluate_health(fresh, now=NOW, required={"challenger_weekly"}) == []
    stale = [HealthRow("challenger_weekly", "ok", NOW - timedelta(days=9))]
    issues = evaluate_health(stale, now=NOW, required={"challenger_weekly"})
    assert len(issues) == 1
    assert issues[0].severity == "warning"


def test_missing_optional_source_does_not_page_before_first_run() -> None:
    assert evaluate_health([], now=NOW, required={"challenger_weekly"}) == []


def test_drift_snapshot_threshold_covers_daily_gap() -> None:
    threshold = DEFAULT_THRESHOLDS["drift_snapshot"]
    assert threshold.optional is True
    fresh = [HealthRow("drift_snapshot", "ok", NOW - timedelta(days=1))]
    assert evaluate_health(fresh, now=NOW, required={"drift_snapshot"}) == []
    stale = [HealthRow("drift_snapshot", "ok", NOW - timedelta(days=2))]
    issues = evaluate_health(stale, now=NOW, required={"drift_snapshot"})
    assert [issue.severity for issue in issues] == ["warning"]
    assert "drift" in issues[0].message


def test_change_gated_wss_sources_tolerate_quiet_minutes() -> None:
    quiet = [
        HealthRow("wss", "ok", NOW - timedelta(seconds=600)),
        HealthRow("wss_book", "ok", NOW - timedelta(seconds=600)),
    ]
    assert evaluate_health(quiet, now=NOW, required={"wss", "wss_book"}) == []

    stale = [
        HealthRow("wss", "ok", NOW - timedelta(seconds=901)),
        HealthRow("wss_book", "ok", NOW - timedelta(seconds=901)),
    ]
    issues = evaluate_health(stale, now=NOW, required={"wss", "wss_book"})
    assert sorted((issue.source, issue.severity) for issue in issues) == [
        ("wss", "critical"),
        ("wss_book", "warning"),
    ]


def test_each_pruned_table_has_its_own_threshold() -> None:
    sources = {f"prune_{table}" for table in PRUNED_TABLES}
    for source in sources:
        threshold = DEFAULT_THRESHOLDS[source]
        assert threshold.optional is True
        assert 2 * 6 * 3_600 < threshold.max_age_s <= 14 * 3_600

    # One pruner fresh does not hide another that stopped running.
    rows = [HealthRow(source, "ok", NOW - timedelta(hours=1)) for source in sources]
    rows[0] = HealthRow(rows[0].source, "ok", NOW - timedelta(hours=14))
    issues = evaluate_health(rows, now=NOW, required=sources)
    assert [(issue.source, issue.severity) for issue in issues] == [
        (rows[0].source, "warning")
    ]


def test_db_backup_pages_when_stale_or_failed() -> None:
    threshold = DEFAULT_THRESHOLDS["db_backup"]
    assert threshold.optional is False
    fresh = [HealthRow("db_backup", "ok", NOW - timedelta(hours=1))]
    assert evaluate_health(fresh, now=NOW, required={"db_backup"}) == []
    stale = [HealthRow("db_backup", "ok", NOW - timedelta(hours=27))]
    issues = evaluate_health(stale, now=NOW, required={"db_backup"})
    assert [issue.severity for issue in issues] == ["critical"]
    failed = [HealthRow("db_backup", "error", NOW - timedelta(hours=1))]
    issues = evaluate_health(failed, now=NOW, required={"db_backup"})
    assert [issue.severity for issue in issues] == ["critical"]


def test_pruned_tables_match_every_record_prune_health_caller() -> None:
    """Every table with a scheduled prune run has a health source, and no phantom."""
    from scripts import prune_quote_ticks, prune_wss_book_updates

    legacy = {prune_quote_ticks.LOCK_NAME, prune_wss_book_updates.LOCK_NAME}
    expected = {spec.name for spec in RETENTION_SPECS} | legacy
    assert set(PRUNED_TABLES) == expected
    assert len(PRUNED_TABLES) == len(expected)

    for module in (prune_quote_ticks, prune_wss_book_updates):
        # The legacy pruner records health for the table named by its lock.
        assert "record_prune_health(store, LOCK_NAME)" in inspect.getsource(module.main)

    # No leftover threshold: a prune_* source without a pruner would warn
    # forever (or hide the real one) and is not evidence of a running job.
    assert {source for source in DEFAULT_THRESHOLDS if source.startswith("prune_")} == {
        prune_health_source(table) for table in PRUNED_TABLES
    }
