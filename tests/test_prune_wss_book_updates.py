"""Tests for raw WSS L2 retention."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.prune_wss_book_updates import prune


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
