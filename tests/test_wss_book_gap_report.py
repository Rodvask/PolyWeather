"""Tests for the WSS book gap report."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scripts.wss_book_gap_report import build_report


class _FakeConnection:
    def __init__(
        self,
        rows: list[tuple[Any, ...]],
        quote_rows: list[tuple[Any, ...]],
    ) -> None:
        self._rows = rows
        self._quote_rows = quote_rows
        self._current = rows

    def execute(self, sql: str, params: tuple[object, ...]) -> _FakeConnection:
        del params
        self._current = self._quote_rows if "FROM quote_ticks" in sql else self._rows
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._current


class _FakeStore:
    def __init__(
        self,
        rows: list[tuple[Any, ...]],
        quote_rows: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self.conn = _FakeConnection(rows, quote_rows or [])


def test_build_report_filters_tokens_by_update_count() -> None:
    now = datetime.now(UTC)
    rows = [
        ("active", now - timedelta(seconds=index), now - timedelta(seconds=index))
        for index in range(10, 0, -1)
    ]
    rows.extend(
        [
            ("idle", now - timedelta(seconds=2), now - timedelta(seconds=2)),
            ("idle", now, now),
        ]
    )
    store = _FakeStore(rows)

    report = build_report(store, hours=1, min_updates=10)

    assert report["rows"] == 12
    assert report["tokens"] == 2
    assert report["active_tokens"] == 1
    assert report["min_updates"] == 10
    assert report["market_filter"] == "all"
    assert report["reception"]["n_gaps"] == 9
    assert report["reception"]["p95_s"] == pytest.approx(1.0)
    assert [item["token_id"] for item in report["worst_token_p95"]] == ["active"]


def test_build_report_filters_tokens_by_quote_activity() -> None:
    now = datetime.now(UTC)
    rows = [
        ("active", now - timedelta(seconds=index), now - timedelta(seconds=index))
        for index in range(10, 0, -1)
    ]
    rows.extend(
        [
            ("idle", now - timedelta(seconds=index), now - timedelta(seconds=index))
            for index in range(10, 0, -1)
        ]
    )
    store = _FakeStore(rows, [("active",)])

    report = build_report(store, hours=1, min_updates=10, min_quote_updates=5)

    assert report["min_quote_updates"] == 5
    assert report["quote_tokens"] == 1
    assert report["active_tokens"] == 1
    assert [item["token_id"] for item in report["worst_token_p95"]] == ["active"]


def test_build_report_can_filter_to_live_markets() -> None:
    store = _FakeStore([])

    report = build_report(store, hours=1, live_only=True)

    assert report["market_filter"] == "live"


def test_build_report_rejects_invalid_arguments() -> None:
    store = _FakeStore([])

    with pytest.raises(ValueError, match="hours must be positive"):
        build_report(store, hours=0)
    with pytest.raises(ValueError, match="min_updates"):
        build_report(store, hours=1, min_updates=0)
    with pytest.raises(ValueError, match="min_quote_updates"):
        build_report(store, hours=1, min_quote_updates=-1)
