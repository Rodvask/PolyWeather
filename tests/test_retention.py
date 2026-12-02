"""Tests for the shared retention windows, pruner and advisory lock."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from polyweather.storage.retention import (
    RETENTION_SPECS,
    get_spec,
    prune,
    prune_lock,
    prune_lock_key,
    run_retention_cli,
)


class _Cursor:
    def __init__(self, *, rowcount: int = 0, row: tuple[Any, ...] | None = None) -> None:
        self.rowcount = rowcount
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _Connection:
    def __init__(
        self,
        *,
        count: int = 0,
        batches: list[int] | None = None,
        locked: bool = True,
        unlock_fails: bool = False,
    ) -> None:
        self.count = count
        self.batches = list(batches or [])
        self.locked = locked
        self.unlock_fails = unlock_fails
        self.commits = 0
        self.deletes = 0
        self.unlocks = 0
        self.rollbacks = 0
        self.statements: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> _Cursor:
        self.statements.append((" ".join(sql.split()), params))
        text = sql.lstrip()
        if text.startswith("SELECT count(*)"):
            return _Cursor(row=(self.count,))
        if text.startswith("WITH old"):
            self.deletes += 1
            return _Cursor(rowcount=self.batches.pop(0) if self.batches else 0)
        if "pg_try_advisory_lock" in sql:
            return _Cursor(row=(self.locked,))
        if "pg_advisory_unlock" in sql:
            self.unlocks += 1
            if self.unlock_fails:
                raise psycopg.OperationalError("current transaction is aborted")
            return _Cursor(row=(True,))
        raise AssertionError(f"unexpected SQL: {sql}")

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class _Store:
    def __init__(self, conn: _Connection) -> None:
        self.conn = conn
        self.health: list[tuple[str, datetime | None, str]] = []

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def record_health(
        self,
        source: str,
        *,
        last_ts: datetime | None,
        status: str,
        lag_s: int | None = None,
    ) -> None:
        del lag_s
        self.health.append((source, last_ts, status))

    def commit(self) -> None:
        self.conn.commit()


def test_every_append_only_table_has_a_window_and_a_reason() -> None:
    names = {spec.name for spec in RETENTION_SPECS}
    assert names == {
        "trade_ticks",
        "book_snapshots",
        "market_snapshots",
        "event_snapshots",
    }
    for spec in RETENTION_SPECS:
        assert spec.age_column, spec.name
        assert spec.keep >= spec.min_keep, spec.name
        assert spec.batch_size >= 1, spec.name
        assert len(spec.reason) > 40, spec.name


def test_data_api_feeds_are_a_permanent_research_corpus() -> None:
    # docs/RESEARCH.md: the corpus starts in January 2025, so a rolling window
    # would start deleting it and fight the per-condition backfills. Only the
    # unscheduled backfill script writes these tables, so growth is not material.
    for name in ("data_api_trades", "data_api_activity"):
        assert name not in {spec.name for spec in RETENTION_SPECS}
        with pytest.raises(KeyError):
            get_spec(name)


def test_windows_are_the_same_as_the_documented_defaults() -> None:
    assert get_spec("trade_ticks").keep == timedelta(days=8)
    assert get_spec("book_snapshots").keep == timedelta(days=30)
    assert get_spec("market_snapshots").keep == timedelta(days=30)
    assert get_spec("event_snapshots").keep == timedelta(days=30)


def test_every_floor_equals_the_documented_window() -> None:
    # The docs promise that a shorter --keep-days is rejected, so the floor is
    # the documented window itself rather than a narrower reader minimum.
    for spec in RETENTION_SPECS:
        assert spec.min_keep == spec.keep, spec.name


def test_rejects_a_book_window_below_the_documented_thirty_days() -> None:
    with pytest.raises(ValueError, match="at least 30"):
        prune(_Store(_Connection()), get_spec("book_snapshots"), keep=timedelta(days=20))

    result = prune(
        _Store(_Connection(count=1)),
        get_spec("book_snapshots"),
        keep=timedelta(days=30),
    )
    assert result["keep_days"] == 30

def test_book_guard_never_deletes_a_referenced_or_newest_row() -> None:
    guard = get_spec("book_snapshots").guard or ""
    assert "shadow_decisions" in guard
    assert "book_observed_at" in guard
    assert "bracket_predictions" in guard
    assert "market_price_observed_at" in guard
    assert "max(" in guard


def test_catalog_guard_never_deletes_a_referenced_or_newest_row() -> None:
    market_guard = get_spec("market_snapshots").guard or ""
    assert "bracket_predictions" in market_guard
    assert "shadow_decisions" in market_guard
    assert "max(" in market_guard
    event_guard = get_spec("event_snapshots").guard or ""
    assert "market_snapshots" in event_guard
    assert "bracket_predictions" in event_guard
    assert "shadow_decisions" in event_guard


def test_dry_run_counts_without_deleting() -> None:
    conn = _Connection(count=7)
    spec = get_spec("trade_ticks")
    result = prune(_Store(conn), spec, apply=False)

    assert result["applied"] is False
    assert result["candidates"] == 7
    assert result["deleted"] == 0
    assert conn.deletes == 0
    assert conn.commits == 0
    count_params = conn.statements[0][1]
    assert isinstance(count_params, dict)
    assert count_params["cutoff"].tzinfo is not None


def test_count_sql_applies_the_guard() -> None:
    conn = _Connection(count=0)
    spec = get_spec("book_snapshots")
    prune(_Store(conn), spec, apply=False)

    sql, params = conn.statements[0]
    assert isinstance(params, dict)
    assert "NOT EXISTS" in sql
    assert "shadow_decisions" in sql
    assert "observed_at <" in sql


def test_apply_batches_until_a_short_batch() -> None:
    conn = _Connection(batches=[3, 3, 1])
    result = prune(_Store(conn), get_spec("trade_ticks"), batch_size=3, apply=True)

    assert result["applied"] is True
    assert result["deleted"] == 7
    assert result["batches"] == 3
    assert conn.deletes == 3
    assert conn.commits == 3


def test_apply_reports_a_single_empty_batch() -> None:
    conn = _Connection(batches=[])
    result = prune(_Store(conn), get_spec("trade_ticks"), apply=True)

    assert result["deleted"] == 0
    assert result["batches"] == 1
    assert conn.commits == 1


def test_delete_sql_batches_by_ctid_and_limit() -> None:
    conn = _Connection(batches=[1])
    result = prune(_Store(conn), get_spec("trade_ticks"), batch_size=5, apply=True)

    sql, params = conn.statements[0]
    assert sql.startswith("WITH old AS")
    assert "ctid" in sql
    assert isinstance(params, dict)
    assert params["batch"] == 5
    assert result["batch_size"] == 5


def test_cutoff_is_relative_to_the_given_clock() -> None:
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    conn = _Connection(count=1)
    result = prune(_Store(conn), get_spec("book_snapshots"), now=now)

    assert result["cutoff"] == (now - timedelta(days=30)).isoformat()
    assert result["keep_days"] == 30


def test_rejects_a_window_below_the_reader_floor() -> None:
    spec = get_spec("trade_ticks")
    with pytest.raises(ValueError, match="at least 8"):
        prune(_Store(_Connection()), spec, keep=timedelta(days=7))


def test_rejects_an_invalid_batch_size() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        prune(_Store(_Connection()), get_spec("trade_ticks"), batch_size=0)


def test_lock_is_skipped_when_another_run_holds_it() -> None:
    conn = _Connection(locked=False)
    with prune_lock(conn, "trade_ticks") as acquired:
        assert acquired is False

    assert conn.unlocks == 0
    assert conn.commits == 0


def test_lock_is_released_after_the_run() -> None:
    conn = _Connection()
    with prune_lock(conn, "trade_ticks") as acquired:
        assert acquired is True

    assert conn.unlocks == 1
    assert conn.commits == 1


def test_lock_failure_does_not_mask_the_pruner_error() -> None:
    conn = _Connection(unlock_fails=True)
    with (
        pytest.raises(RuntimeError, match="prune failed"),
        prune_lock(conn, "trade_ticks") as acquired,
    ):
        assert acquired is True
        raise RuntimeError("prune failed")

    assert conn.unlocks == 1
    assert conn.rollbacks == 1


def test_lock_key_is_stable_and_table_specific() -> None:
    assert prune_lock_key("trade_ticks") == prune_lock_key("trade_ticks")
    assert prune_lock_key("trade_ticks") != prune_lock_key("book_snapshots")
    for name in ("trade_ticks", "book_snapshots", "market_snapshots", "event_snapshots"):
        key = prune_lock_key(name)
        assert -(2**63) <= key < 2**63


def test_cli_dry_run_prints_the_candidates(monkeypatch, capsys) -> None:
    conn = _Connection(count=4)
    store = _Store(conn)
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: store,
    )
    code = run_retention_cli(
        [get_spec("trade_ticks")],
        description="test",
        argv=["--dsn", "postgresql://test"],
    )

    assert code == 0
    output = capsys.readouterr().out
    assert "would delete=4 rows from trade_ticks" in output
    assert conn.deletes == 0
    assert store.health == []


def test_cli_apply_records_prune_health(monkeypatch, capsys) -> None:
    conn = _Connection(batches=[1])
    store = _Store(conn)
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: store,
    )
    code = run_retention_cli(
        [get_spec("trade_ticks")],
        description="test",
        argv=["--dsn", "postgresql://test", "--apply"],
    )

    assert code == 0
    assert "deleted=1 rows from trade_ticks" in capsys.readouterr().out
    assert [(source, status) for source, _, status in store.health] == [("prune_trade_ticks", "ok")]
    last_ts = store.health[0][1]
    assert last_ts is not None
    assert last_ts.tzinfo is not None


def test_cli_skips_cleanly_when_the_lock_is_taken(monkeypatch, capsys) -> None:
    conn = _Connection(locked=False)
    store = _Store(conn)
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: store,
    )
    code = run_retention_cli(
        [get_spec("book_snapshots")],
        description="test",
        argv=["--dsn", "postgresql://test", "--apply"],
    )

    assert code == 0
    output = capsys.readouterr().out
    assert output == (
        "skipped book_snapshots: advisory lock held by another retention run\n"
    )
    assert conn.deletes == 0
    # A run that pruned nothing is not evidence that the job works.
    assert store.health == []


@pytest.mark.parametrize("name", [spec.name for spec in RETENTION_SPECS])
def test_cli_skip_json_keeps_the_window_of_every_spec(monkeypatch, capsys, name: str) -> None:
    """A skipped run reports the same window a real run would have used."""
    spec = get_spec(name)
    conn = _Connection(locked=False)
    store = _Store(conn)
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: store,
    )

    code = run_retention_cli(
        [spec],
        description="test",
        argv=["--dsn", "postgresql://test", "--apply", "--json"],
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "table": spec.table,
        "keep_days": spec.keep_days,
        "applied": False,
        "candidates": None,
        "deleted": 0,
        "batches": 0,
        "skipped": True,
        "reason": "advisory lock held by another retention run",
    }


@pytest.mark.parametrize("name", [spec.name for spec in RETENTION_SPECS])
def test_cli_skip_json_reports_the_requested_keep_days_override(
    monkeypatch,
    capsys,
    name: str,
) -> None:
    """A skipped run reports the window that was requested, not the spec default."""
    spec = get_spec(name)
    requested = spec.keep_days + 7
    conn = _Connection(locked=False)
    store = _Store(conn)
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: store,
    )

    code = run_retention_cli(
        [spec],
        description="test",
        argv=[
            "--dsn",
            "postgresql://test",
            "--apply",
            "--json",
            "--keep-days",
            f"{requested:g}",
        ],
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] is True
    assert payload["keep_days"] == requested


def test_cli_rejects_a_window_below_the_floor(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "polyweather.storage.retention.PostgresStore",
        lambda dsn: _Store(_Connection()),
    )
    with pytest.raises(SystemExit) as exc:
        run_retention_cli(
            [get_spec("trade_ticks")],
            description="test",
            argv=["--dsn", "postgresql://test", "--keep-days", "3"],
        )

    assert exc.value.code == 2
    assert "at least 8" in capsys.readouterr().err
