"""Tests for raw WSS quote-tick retention."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.prune_quote_ticks import MIN_KEEP_DAYS, prune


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
        if sql.lstrip().startswith("WITH old"):
            self.delete_calls += 1
            return _Cursor(rowcount=self.batches.pop(0) if self.batches else 0)
        raise AssertionError(f"unexpected SQL: {sql}")

    def commit(self) -> None:
        self.commits += 1


class _Store:
    def __init__(self, conn: _Connection) -> None:
        self.conn = conn


def test_quote_prune_dry_run_reports_candidates_without_deleting() -> None:
    conn = _Connection(count=7)
    result = prune(_Store(conn), keep_days=14, apply=False)

    assert result["applied"] is False
    assert result["candidates"] == 7
    assert result["deleted"] == 0
    assert conn.delete_calls == 0
    assert conn.commits == 0


def test_quote_prune_apply_batches_until_short_batch() -> None:
    conn = _Connection(batches=[2, 1])
    result = prune(_Store(conn), keep_days=14, batch_size=2, apply=True)

    assert result["applied"] is True
    assert result["deleted"] == 3
    assert result["batches"] == 2
    assert conn.delete_calls == 2
    assert conn.commits == 2


def test_quote_prune_rejects_retention_below_weekly_window() -> None:
    with pytest.raises(ValueError, match=f"at least {MIN_KEEP_DAYS}"):
        prune(_Store(_Connection()), keep_days=MIN_KEEP_DAYS - 0.1)


def test_quote_prune_rejects_invalid_batch_size() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        prune(_Store(_Connection()), keep_days=14, batch_size=0)
