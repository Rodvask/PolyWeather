"""Tests for raw WSS L2 retention."""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pytest

from scripts.prune_wss_book_updates import main, prune


class _Cursor:
    def __init__(self, *, rowcount: int = 0, row: tuple[Any, ...] | None = None) -> None:
        self.rowcount = rowcount
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _Connection:
    def __init__(self, *, count: int = 0, batches: list[int] | None = None) -> None:
        self.count = count
        self.batches = list(batches or [])
        self.commits = 0
        self.delete_calls = 0

    def execute(self, sql: str, params: tuple[object, ...]) -> _Cursor:
        del params
        if "SELECT count(*)" in sql:
            return _Cursor(row=(self.count,))
        if sql.lstrip().startswith("DELETE"):
            self.delete_calls += 1
            return _Cursor(rowcount=self.batches.pop(0) if self.batches else 0)
        raise AssertionError(f"unexpected SQL: {sql}")

    def commit(self) -> None:
        self.commits += 1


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


@contextmanager
def _lock(acquired: bool) -> Any:
    yield acquired


def test_prune_dry_run_reports_candidates_without_deleting() -> None:
    conn = _Connection(count=7)
    result = prune(_Store(conn), keep_hours=30, apply=False)

    assert result["applied"] is False
    assert result["candidates"] == 7
    assert result["deleted"] == 0
    assert conn.delete_calls == 0
    assert conn.commits == 0


def test_prune_apply_batches_until_short_batch() -> None:
    conn = _Connection(batches=[2, 1])
    result = prune(_Store(conn), keep_hours=24, batch_size=2, apply=True)

    assert result["applied"] is True
    assert result["deleted"] == 3
    assert result["batches"] == 2
    assert conn.delete_calls == 2
    assert conn.commits == 2


def test_prune_rejects_retention_shorter_than_g1_window() -> None:
    with pytest.raises(ValueError, match="at least 24"):
        prune(_Store(_Connection()), keep_hours=23.9)


def test_prune_allows_exactly_the_g1_window() -> None:
    # Snapshot-only rows are cheap to keep, but the default retention still has
    # to cover the 24 h G1 window.
    conn = _Connection(count=1)
    result = prune(_Store(conn), keep_hours=24)

    assert result["keep_hours"] == 24
    assert result["candidates"] == 1


def test_prune_rejects_invalid_batch_size() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        prune(_Store(_Connection()), keep_hours=24, batch_size=0)


def test_prune_main_skips_when_the_advisory_lock_is_taken(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = _Connection(count=5)
    store = _Store(conn)
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.PostgresStore",
        lambda dsn: store,
    )
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.prune_lock",
        lambda store_conn, name: _lock(False),
    )
    monkeypatch.setattr(sys, "argv", ["prune_wss_book_updates.py", "--apply"])

    assert main() == 0
    # Same line as the shared retention report (``skipped <table>: <reason>``).
    assert capsys.readouterr().out == (
        "skipped wss_book_updates: advisory lock held by another retention run\n"
    )
    assert conn.delete_calls == 0
    assert store.health == []


def test_prune_skip_json_uses_the_shared_result_shape(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = _Connection(count=5)
    store = _Store(conn)
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.PostgresStore",
        lambda dsn: store,
    )
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.prune_lock",
        lambda store_conn, name: _lock(False),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["prune_wss_book_updates.py", "--apply", "--json"],
    )

    assert main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "table": "wss_book_updates",
        "keep_hours": 30.0,
        "applied": False,
        "candidates": None,
        "deleted": 0,
        "batches": 0,
        "skipped": True,
        "reason": "advisory lock held by another retention run",
    }
    assert conn.delete_calls == 0


def test_prune_main_prunes_when_it_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = _Connection(count=5)
    store = _Store(conn)
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.PostgresStore",
        lambda dsn: store,
    )
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.prune_lock",
        lambda store_conn, name: _lock(True),
    )
    monkeypatch.setattr(sys, "argv", ["prune_wss_book_updates.py"])

    assert main() == 0
    assert "would delete=5" in capsys.readouterr().out
    assert store.health == []


def test_prune_main_records_prune_health_after_apply(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = _Connection(batches=[1])
    store = _Store(conn)
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.PostgresStore",
        lambda dsn: store,
    )
    monkeypatch.setattr(
        "scripts.prune_wss_book_updates.prune_lock",
        lambda store_conn, name: _lock(True),
    )
    monkeypatch.setattr(sys, "argv", ["prune_wss_book_updates.py", "--apply"])

    assert main() == 0
    assert "deleted=1" in capsys.readouterr().out
    health = [(source, status) for source, _, status in store.health]
    assert health == [("prune_wss_book_updates", "ok")]
    last_ts = store.health[0][1]
    assert last_ts is not None
    assert last_ts.tzinfo is not None
