from __future__ import annotations

import pytest

from scripts.daily_refresh import _champion_version


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _Conn:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.params: tuple[object, ...] | None = None

    def execute(self, _query: str, params: tuple[object, ...]) -> _Cursor:
        self.params = params
        return _Cursor(self.rows)


class _Store:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.conn = _Conn(rows)


def test_champion_version_reads_scoped_route() -> None:
    store = _Store([("champion-v1",)])
    version = _champion_version(
        store,  # type: ignore[arg-type]
        family="equal_weight_residual_ensemble",
        lead_days=2,
    )
    assert version == "champion-v1"
    assert store.conn.params == ("equal_weight_residual_ensemble", 2)


def test_champion_version_none_falls_back() -> None:
    assert (
        _champion_version(
            _Store([]),  # type: ignore[arg-type]
            family="equal_weight_residual_ensemble",
            lead_days=1,
        )
        is None
    )


def test_champion_version_rejects_duplicate_scope() -> None:
    with pytest.raises(RuntimeError, match="multiple champions"):
        _champion_version(
            _Store([("a",), ("b",)]),  # type: ignore[arg-type]
            family="equal_weight_residual_ensemble",
            lead_days=1,
        )
