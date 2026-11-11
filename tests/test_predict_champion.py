from __future__ import annotations

from pathlib import Path

import pytest

from scripts.predict_brackets import _champion_for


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


def test_champion_for_scopes_to_family_and_lead() -> None:
    store = _Store(
        [
            (
                "champion-v1",
                "equal_weight_residual_ensemble",
                "/tmp/champion.json",
                {"lead_days": 1},
            ),
        ],
    )
    version, family, path, config = _champion_for(
        store,  # type: ignore[arg-type]
        lead=1,
        family="equal_weight_residual_ensemble",
    )
    assert version == "champion-v1"
    assert family == "equal_weight_residual_ensemble"
    assert path == Path("/tmp/champion.json")
    assert config["lead_days"] == 1
    assert store.conn.params == (
        1,
        "equal_weight_residual_ensemble",
        "equal_weight_residual_ensemble",
    )


def test_champion_for_requires_family_when_multiple_scopes() -> None:
    store = _Store(
        [
            ("ensemble", "equal_weight_residual_ensemble", "/tmp/e.json", {}),
            ("nowcast", "metar_nowcast_empirical_residual", "/tmp/n.json", {}),
        ],
    )
    with pytest.raises(ValueError, match="multiple champions"):
        _champion_for(store, lead=1, family=None)  # type: ignore[arg-type]


def test_champion_for_reports_missing_scope() -> None:
    store = _Store([])
    with pytest.raises(ValueError, match="no champion"):
        _champion_for(store, lead=2, family=None)  # type: ignore[arg-type]
