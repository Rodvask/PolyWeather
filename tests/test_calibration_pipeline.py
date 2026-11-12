from __future__ import annotations

import sys
from datetime import date

import pytest

from scripts import benchmark_closed, walk_forward_ensemble


def test_artifact_output_rejects_forward_holdout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "walk_forward_ensemble.py",
            "--end",
            "2026-11-10",
            "--artifact-out",
            "/tmp/calibration.json",
            "--model-version",
            "cal-test",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        walk_forward_ensemble.main()
    assert exc.value.code == 2


def test_artifact_output_requires_model_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "walk_forward_ensemble.py",
            "--artifact-out",
            "/tmp/calibration.json",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        walk_forward_ensemble.main()
    assert exc.value.code == 2


def test_market_calibration_artifact_requires_nowcast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed.py",
            "--start",
            "2026-10-04",
            "--end",
            "2026-11-08",
            "--calibration-artifact-out",
            "/tmp/calibration.json",
            "--calibration-model-version",
            "cal-test",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        benchmark_closed.main()
    assert exc.value.code == 2


def test_market_calibration_artifact_rejects_forward_holdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed.py",
            "--start",
            "2026-10-04",
            "--end",
            "2026-11-10",
            "--nowcast-cutoff",
            "15",
            "--calibration-artifact-out",
            "/tmp/calibration.json",
            "--calibration-model-version",
            "cal-test",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        benchmark_closed.main()
    assert exc.value.code == 2


def test_market_calibration_walk_forward_requires_nowcast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed.py",
            "--start",
            "2026-10-04",
            "--end",
            "2026-11-08",
            "--nowcast-calibration-walk-forward",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        benchmark_closed.main()
    assert exc.value.code == 2


def test_shrinkage_selection_uses_prior_score_and_raw_fallback() -> None:
    def row(probability: float) -> tuple[object, ...]:
        return (
            date(2026, 1, 1),
            "KLAX",
            {"a": 0.5, "b": 0.5},
            {"a": probability, "b": 1.0 - probability},
            {"a": 0.5, "b": 0.5},
            "a",
            ("a", "b"),
        )

    rows = {0.0: [row(0.5)] * 30, 1.0: [row(0.9)] * 30}
    selected = benchmark_closed._select_shrinkage(
        rows,
        min_events=30,
        objective="brier",
    )
    assert selected == 1.0
    assert (
        benchmark_closed._select_shrinkage(
            rows,
            min_events=31,
            objective="brier",
        )
        == 0.0
    )


def test_calibration_blend_weights_require_walk_forward(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_closed.py",
            "--start",
            "2026-10-04",
            "--end",
            "2026-11-08",
            "--calibration-blend-weights",
            "0.5",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        benchmark_closed.main()
    assert exc.value.code == 2
