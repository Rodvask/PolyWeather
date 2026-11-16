"""Tests for the G1 feed checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from scripts.gate_g1 import (
    METAR_FRESHNESS_S,
    METAR_PUBLICATION_TOLERANCE_S,
    METAR_REPORT_CADENCE_S,
    _quote_gap,
    _wss_book_gap,
    _wss_book_global_gap,
)


def test_metar_freshness_threshold_is_65_minutes() -> None:
    assert METAR_REPORT_CADENCE_S == 3_600.0
    assert METAR_PUBLICATION_TOLERANCE_S == 300.0
    assert METAR_FRESHNESS_S == 3_900.0


class _Result:
    def __init__(
        self,
        *,
        rows: list[tuple[Any, ...]] | None = None,
        one: tuple[Any, ...] | None = None,
    ) -> None:
        self._rows = rows or []
        self._one = one

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._one


class _QuoteStore:
    def __init__(self, now: datetime) -> None:
        self.conn = self

    def execute(self, sql: str, params: tuple[object, ...]) -> _Result:
        del sql, params
        return _Result(rows=[(datetime.now(UTC) - timedelta(seconds=1),)])


class _WssStore:
    def __init__(
        self,
        now: datetime,
        *,
        first: datetime,
        quote_tokens: tuple[str, ...] = ("token",),
        book_rows: list[tuple[str, datetime]] | None = None,
    ) -> None:
        self.conn = self
        self._now = now
        self._first = first
        self._quote_tokens = quote_tokens
        self._book_rows = book_rows or [
            ("token", now - timedelta(seconds=20)),
            ("token", now),
        ]

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> _Result:
        if "min(received_at)" in sql:
            return _Result(one=(self._first, self._now, len(self._book_rows)))
        if "FROM quote_ticks" in sql:
            return _Result(rows=[(token_id,) for token_id in self._quote_tokens])
        if "FROM wss_book_updates" in sql:
            rows = self._book_rows
            if "token_id = ANY" in sql:
                token_filter = set(params[2])  # type: ignore[arg-type]
                rows = [row for row in rows if row[0] in token_filter]
            if "SELECT received_at" in sql:
                return _Result(rows=[(received_at,) for _, received_at in rows])
            return _Result(rows=rows)
        raise AssertionError(f"unexpected SQL: {sql}")


def _book_rows_with_large_max(
    now: datetime,
) -> list[tuple[str, datetime]]:
    start = now - timedelta(minutes=20)
    cursor = start + timedelta(minutes=6)
    timestamps = [start]
    for _ in range(100):
        timestamps.append(cursor)
        cursor += timedelta(seconds=1)
    cursor += timedelta(seconds=300)
    for _ in range(100):
        timestamps.append(cursor)
        cursor += timedelta(seconds=1)
    return [("token", timestamp) for timestamp in timestamps]


def test_quote_gap_is_not_live_book_gap() -> None:
    now = datetime.now(UTC)
    store = _QuoteStore(now)

    check = _quote_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "quote_gap"
    assert check.name != "live_book_gap"


def test_wss_book_gap_uses_book_table() -> None:
    now = datetime.now(UTC)
    store = _WssStore(now, first=now - timedelta(hours=25))

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "live_book_gap"
    assert check.status == "fail"
    assert check.metrics["tokens_with_book"] == 1
    assert check.metrics["quote_tokens"] == 1


def test_wss_book_gap_max_is_informational() -> None:
    now = datetime.now(UTC)
    store = _WssStore(
        now,
        first=now - timedelta(hours=25),
        book_rows=_book_rows_with_large_max(now),
    )

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.status == "pass"
    assert check.metrics["max_s"] > 120.0
    assert check.metrics["p95_s"] < 5.0
    assert check.metrics["max_informational"] is True


def test_wss_book_gap_fails_when_active_token_has_no_book() -> None:
    now = datetime.now(UTC)
    rows = [
        ("covered", received_at)
        for _, received_at in _book_rows_with_large_max(now)
    ]
    store = _WssStore(
        now,
        first=now - timedelta(hours=25),
        quote_tokens=("covered", "missing"),
        book_rows=rows,
    )

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.status == "fail"
    assert check.metrics["tokens_with_book"] == 1
    assert check.metrics["coverage"] == 0.5
    assert "coverage=1/2" in check.detail


def test_wss_book_gap_single_row_is_not_coverage() -> None:
    now = datetime.now(UTC)
    rows = _book_rows_with_large_max(now)
    rows.append(("single", now))
    store = _WssStore(
        now,
        first=now - timedelta(hours=25),
        quote_tokens=("token", "single"),
        book_rows=rows,
    )

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.status == "fail"
    assert check.metrics["tokens_with_book"] == 2
    assert check.metrics["tokens_with_gaps"] == 1
    assert check.metrics["coverage"] == 0.5
    assert "coverage=1/2" in check.detail


def test_wss_book_global_gap_is_informational() -> None:
    now = datetime.now(UTC)
    store = _WssStore(now, first=now - timedelta(hours=25))

    check = _wss_book_global_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "wss_book_global_gap"
    assert check.status == "info"
    assert check.metrics["informational"] is True


def test_wss_book_gap_blocks_short_window() -> None:
    now = datetime.now(UTC)
    store = _WssStore(now, first=now - timedelta(hours=1))

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "live_book_gap"
    assert check.status == "blocked"
    assert "insufficient WSS window" in check.detail
