"""Tests for the G1 feed checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from scripts.gate_g1 import _quote_gap, _wss_book_gap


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
    def __init__(self, now: datetime, *, first: datetime) -> None:
        self.conn = self
        self._now = now
        self._first = first

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> _Result:
        del params
        if "min(received_at)" in sql:
            return _Result(one=(self._first, self._now, 10))
        return _Result(
            rows=[
                ("token", self._now - timedelta(seconds=20)),
                ("token", self._now),
            ],
        )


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
    assert check.metrics["tokens"] == 1


def test_wss_book_gap_blocks_short_window() -> None:
    now = datetime.now(UTC)
    store = _WssStore(now, first=now - timedelta(hours=1))

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "live_book_gap"
    assert check.status == "blocked"
    assert "insufficient WSS window" in check.detail
