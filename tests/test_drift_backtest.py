from __future__ import annotations

from datetime import date, timedelta

import pytest

from polyweather.models.drift import ResidualPoint
from scripts.drift_backtest import (
    DriftOutcome,
    _future_stats,
    evaluate_scope,
    summarize_outcomes,
)


def test_future_stats_excludes_cutoff_and_future_beyond_horizon() -> None:
    cutoff = date(2026, 11, 9)
    points = [
        ResidualPoint(cutoff, 99.0),
        ResidualPoint(cutoff + timedelta(days=1), 2.0),
        ResidualPoint(cutoff + timedelta(days=7), -4.0),
        ResidualPoint(cutoff + timedelta(days=8), 100.0),
    ]
    assert _future_stats(points, cutoff=cutoff, horizon=7) == (2, 3.0, -1.0)


def test_evaluate_scope_does_not_use_future_residuals_in_detector() -> None:
    cutoff = date(2026, 11, 9)
    points = [
        ResidualPoint(cutoff - timedelta(days=offset), 1.0)
        for offset in range(14, 42)
    ] + [
        ResidualPoint(cutoff - timedelta(days=offset), 2.0)
        for offset in range(14)
    ]
    future = [
        ResidualPoint(cutoff + timedelta(days=offset), 10.0)
        for offset in range(1, 8)
    ]
    outcomes = evaluate_scope(
        points,
        future_points=future,
        start=cutoff,
        end=cutoff,
        horizon=7,
        step_days=1,
        min_future_samples=5,
        recent_days=14,
        reference_days=28,
        min_samples=5,
    )
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.status == "warning"
    assert outcome.current_mae == pytest.approx(2.0)
    assert outcome.future_mae == pytest.approx(10.0)
    assert outcome.future_ratio == pytest.approx(5.0)
    assert outcome.worse is True


def test_summarize_outcomes_groups_by_status() -> None:
    outcomes = [
        DriftOutcome("ok", 1.0, 2.0, 2.0, 0.0, 1.0, False),
        DriftOutcome("ok", 1.0, 2.0, 4.0, 1.0, 2.0, True),
        DriftOutcome("warning", 0.5, 4.0, 6.0, -1.0, 1.5, True),
    ]
    summary = summarize_outcomes(outcomes)
    assert summary["ok"]["observations"] == 2
    assert summary["ok"]["future_mae"] == pytest.approx(3.0)
    assert summary["ok"]["future_ratio_mean"] == pytest.approx(1.5)
    assert summary["ok"]["worse_share"] == pytest.approx(0.5)
    assert summary["warning"]["observations"] == 1
    assert summary["warning"]["future_ratio_median"] == pytest.approx(1.5)
