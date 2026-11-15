"""Tests for the WSS book gap report."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scripts.wss_book_gap_report import build_report


class _FakeConnection:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def execute(self, sql: str, params: tuple[object, ...]) -> _FakeConnection:
        del sql, params
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _FakeStore:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.conn = _FakeConnection(rows)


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
    assert report["market_filter"] == "active"
    assert report["reception"]["n_gaps"] == 9
    assert report["reception"]["p95_s"] == pytest.approx(1.0)
    assert [item["token_id"] for item in report["worst_token_p95"]] == ["active"]


def test_build_report_can_include_inactive_markets() -> None:
    store = _FakeStore([])

    report = build_report(store, hours=1, include_inactive=True)

    assert report["market_filter"] == "all"


def test_build_report_rejects_invalid_arguments() -> None:
    store = _FakeStore([])

    with pytest.raises(ValueError, match="hours must be positive"):
        build_report(store, hours=0)
    with pytest.raises(ValueError, match="min_updates"):
        build_report(store, hours=1, min_updates=0)
