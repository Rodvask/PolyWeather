from __future__ import annotations

from datetime import UTC, date, datetime

from scripts.calibration_ab import (
    _cluster_bootstrap,
    _latest_run_by_model,
    _pair_rows,
)

TARGET = date(2026, 11, 11)
AS_OF = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)


def _row(
    *,
    run_id: int,
    model: str,
    label: str,
    kind: str,
    low: float | None,
    high: float | None,
    probability: float,
    as_of: datetime = AS_OF,
) -> tuple[object, ...]:
    return (
        run_id,
        as_of,
        TARGET,
        model,
        1,
        "KMIA",
        "highest",
        None,
        label,
        kind,
        low,
        high,
        "F",
        probability,
        70,
        "F",
    )


def _complete_rows() -> list[tuple[object, ...]]:
    base = [
        _row(
            run_id=1,
            model="ensemble",
            label="below",
            kind="lower_tail",
            low=None,
            high=69,
            probability=0.2,
        ),
        _row(
            run_id=1,
            model="ensemble",
            label="around",
            kind="closed",
            low=69,
            high=71,
            probability=0.5,
        ),
        _row(
            run_id=1,
            model="ensemble",
            label="above",
            kind="upper_tail",
            low=71,
            high=None,
            probability=0.3,
        ),
    ]
    calibrated = [
        _row(
            run_id=2,
            model="ensemble+calibration",
            label="below",
            kind="lower_tail",
            low=None,
            high=69,
            probability=0.1,
        ),
        _row(
            run_id=2,
            model="ensemble+calibration",
            label="around",
            kind="closed",
            low=69,
            high=71,
            probability=0.8,
        ),
        _row(
            run_id=2,
            model="ensemble+calibration",
            label="above",
            kind="upper_tail",
            low=71,
            high=None,
            probability=0.1,
        ),
    ]
    return [*base, *calibrated]


def test_pairs_latest_model_runs_per_ladder() -> None:
    rows = _complete_rows()
    pairs, skipped = _pair_rows(
        rows,
        start=TARGET,
        end=TARGET,
        lead=1,
        decision_cutoff=False,
    )
    assert len(pairs) == 3
    assert sum(pair.outcome for pair in pairs) == 1
    assert skipped == {
        "late_rows": 0,
        "metadata_mismatch": 0,
        "missing_pairs": 0,
        "incomplete_groups": 0,
    }


def test_latest_run_selection_ignores_older_snapshots() -> None:
    rows = [
        _row(
            run_id=1,
            model="ensemble",
            label="below",
            kind="lower_tail",
            low=None,
            high=69,
            probability=0.2,
            as_of=datetime(2026, 11, 11, 10, 0, tzinfo=UTC),
        ),
        _row(
            run_id=9,
            model="ensemble",
            label="below",
            kind="lower_tail",
            low=None,
            high=69,
            probability=0.3,
        ),
    ]
    selected = _latest_run_by_model(rows, "ensemble")
    assert selected == {(TARGET, 1, "KMIA"): 9}


def test_pairing_drops_late_snapshots() -> None:
    late = [
        (*row[:1], datetime(2026, 11, 11, 21, 0, tzinfo=UTC), *row[2:])
        for row in _complete_rows()
    ]
    pairs, skipped = _pair_rows(
        late,
        start=TARGET,
        end=TARGET,
        lead=1,
        decision_cutoff=True,
    )
    assert pairs == []
    assert skipped["late_rows"] == 6


def test_cluster_bootstrap_is_deterministic() -> None:
    values = {"a": [1.0, -1.0], "b": [0.0]}
    first = _cluster_bootstrap(values, samples=100, seed=7)
    second = _cluster_bootstrap(values, samples=100, seed=7)
    assert first == second
    assert first[0] <= 0.0 <= first[1]
