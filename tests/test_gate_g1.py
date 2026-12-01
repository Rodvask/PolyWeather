"""Tests for the G1 feed checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from scripts.gate_g1 import (
    METAR_FRESHNESS_S,
    METAR_PUBLICATION_TOLERANCE_S,
    METAR_REPORT_CADENCE_S,
    WSS_SNAPSHOT_GAP_S,
    WSS_SNAPSHOT_INTERVAL_S,
    WSS_SNAPSHOT_SLACK_S,
    _quote_gap,
    _wss_book_gap,
    _wss_book_global_gap,
)


def test_metar_freshness_threshold_is_65_minutes() -> None:
    assert METAR_REPORT_CADENCE_S == 3_600.0
    assert METAR_PUBLICATION_TOLERANCE_S == 300.0
    assert METAR_FRESHNESS_S == 3_900.0


def test_snapshot_gap_threshold_is_two_intervals_plus_slack() -> None:
    assert WSS_SNAPSHOT_INTERVAL_S == 60.0
    assert WSS_SNAPSHOT_GAP_S == 2 * WSS_SNAPSHOT_INTERVAL_S + WSS_SNAPSHOT_SLACK_S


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
    """Fake store; ``book_rows`` are ``(token_id, received_at, is_snapshot)``."""

    def __init__(
        self,
        now: datetime,
        *,
        first: datetime,
        quote_tokens: tuple[str, ...] = ("token",),
        book_rows: list[tuple[str, datetime, bool]] | None = None,
    ) -> None:
        self.conn = self
        self._now = now
        self._first = first
        self._quote_tokens = quote_tokens
        self._book_rows = (
            book_rows
            if book_rows is not None
            else [
                ("token", now - timedelta(seconds=120), True),
                ("token", now, True),
            ]
        )

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> _Result:
        if "min(received_at)" in sql:
            return _Result(one=(self._first, self._now, len(self._book_rows)))
        if "FROM quote_ticks" in sql:
            return _Result(rows=[(token_id,) for token_id in self._quote_tokens])
        if "FROM wss_book_updates" in sql:
            rows = self._book_rows
            if "is_snapshot IS TRUE" in sql:
                rows = [row for row in rows if row[2] is True]
            if "token_id = ANY" in sql:
                token_filter = set(params[2])  # type: ignore[arg-type]
                rows = [row for row in rows if row[0] in token_filter]
            if "SELECT received_at" in sql:
                return _Result(rows=[(received_at,) for _, received_at, _ in rows])
            return _Result(rows=[(token_id, received_at) for token_id, received_at, _ in rows])
        raise AssertionError(f"unexpected SQL: {sql}")


def _snapshot_series(
    now: datetime,
    *,
    token_id: str = "token",
    count: int = 20,
    interval_s: float = 60.0,
) -> list[tuple[str, datetime, bool]]:
    start = now - timedelta(seconds=interval_s * count)
    return [
        (token_id, start + timedelta(seconds=interval_s * index), True)
        for index in range(count + 1)
    ]


def test_quote_gap_is_not_live_book_gap() -> None:
    now = datetime.now(UTC)
    store = _QuoteStore(now)

    check = _quote_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "quote_gap"
    assert check.name != "live_book_gap"


def test_wss_book_gap_passes_at_snapshot_cadence() -> None:
    now = datetime.now(UTC)
    store = _WssStore(
        now,
        first=now - timedelta(hours=25),
        book_rows=_snapshot_series(now),
    )

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.name == "live_book_gap"
    assert check.status == "pass"
    assert 59.0 <= check.metrics["p95_s"] <= 61.0
    assert check.metrics["coverage"] == 1.0
    assert check.metrics["snapshot_gap_s"] == WSS_SNAPSHOT_GAP_S


def test_wss_book_gap_fails_when_snapshot_cadence_stalls() -> None:
    now = datetime.now(UTC)
    start = now - timedelta(hours=1)
    # Snapshots every 10 minutes instead of the collector's 60 s cadence.
    rows = [("token", start + timedelta(seconds=600 * index), True) for index in range(7)]
    store = _WssStore(now, first=now - timedelta(hours=25), book_rows=rows)

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.status == "fail"
    assert check.metrics["p95_s"] > WSS_SNAPSHOT_GAP_S


def test_wss_book_gap_ignores_legacy_delta_rows() -> None:
    now = datetime.now(UTC)
    rows = _snapshot_series(now)
    rows.extend(
        ("token", now - timedelta(seconds=index * 3), False) for index in range(1, 200)
    )
    store = _WssStore(now, first=now - timedelta(hours=25), book_rows=rows)

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.status == "pass"
    assert check.metrics["rows"] == len(_snapshot_series(now))
    assert 59.0 <= check.metrics["p95_s"] <= 61.0


def test_wss_book_gap_fails_when_active_token_has_no_snapshot() -> None:
    now = datetime.now(UTC)
    rows = _snapshot_series(now, token_id="covered")
    rows.extend(("missing", now - timedelta(seconds=index * 3), False) for index in range(1, 5))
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


def test_wss_book_gap_single_snapshot_is_not_coverage() -> None:
    now = datetime.now(UTC)
    rows = _snapshot_series(now)
    rows.append(("single", now, True))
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


def test_wss_book_gap_max_is_informational() -> None:
    now = datetime.now(UTC)
    rows = [
        ("token", now - timedelta(seconds=4_000 + 60 * index), True) for index in range(40)
    ]
    # A quiet token that only writes again much later must not fail the gate.
    rows.append(("token", now, True))
    store = _WssStore(now, first=now - timedelta(hours=25), book_rows=rows)

    check = _wss_book_gap(store, now=now, hours=24)  # type: ignore[arg-type]

    assert check.status == "pass"
    assert check.metrics["max_s"] > 120.0
    assert check.metrics["max_informational"] is True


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
