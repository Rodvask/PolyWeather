from datetime import UTC, date, datetime

import pytest

from polyweather.models.prediction_eval import (
    ScoredBracket,
    reliability_bins,
    select_latest_runs,
    summarize_predictions,
)

OBSERVED_AT = datetime(2026, 11, 10, 12, tzinfo=UTC)


def test_perfect_predictions_and_market_subset() -> None:
    rows = [
        ScoredBracket("run:1:a", "0.5", 1.0, True, 0.6, "book", OBSERVED_AT),
        ScoredBracket("run:1:a", "0.5", 0.0, False, 0.4, "book", OBSERVED_AT),
        ScoredBracket("run:1:b", "0.5", 1.0, True, 0.7, "book", OBSERVED_AT),
        ScoredBracket("run:1:b", "0.5", 0.0, False, 0.3, "book", OBSERVED_AT),
    ]

    metrics = summarize_predictions(rows)

    assert metrics["n"] == 4
    assert metrics["brier"] == 0.0
    assert metrics["logloss"] < 1e-9
    assert metrics["top1"] == 1.0
    assert metrics["n_market"] == 4
    assert metrics["model_brier_market"] == 0.0
    assert metrics["market_brier"] == pytest.approx(0.125)
    assert metrics["skill"] == pytest.approx(1.0)


def test_book_without_timestamp_is_not_market_comparison() -> None:
    rows = [
        ScoredBracket("run:1:a", "0.5", 0.8, True, 0.5, "book"),
        ScoredBracket("run:1:a", "0.5", 0.2, False, 0.5, "book"),
    ]

    metrics = summarize_predictions(rows)

    assert metrics["n_market"] == 0.0
    assert metrics["market_brier"] != metrics["market_brier"]


def test_gamma_is_not_used_for_market_comparison() -> None:
    rows = [
        ScoredBracket("run:1:a", "0.5", 0.8, True, 0.5, "gamma"),
        ScoredBracket("run:1:a", "0.5", 0.2, False, 0.5, "gamma"),
    ]

    metrics = summarize_predictions(rows)

    assert metrics["n_market"] == 0.0
    assert metrics["market_brier"] != metrics["market_brier"]


def test_empty_rows_report_nan() -> None:
    metrics = summarize_predictions([])

    assert metrics["n"] == 0.0
    assert metrics["brier"] != metrics["brier"]
    assert metrics["calibration_slope"] != metrics["calibration_slope"]


def test_summary_reports_calibration_slope() -> None:
    rows = [
        ScoredBracket("run:1:a", "0.2", 0.2, False),
        ScoredBracket("run:1:a", "0.4", 0.4, True),
        ScoredBracket("run:1:b", "0.6", 0.6, False),
        ScoredBracket("run:1:b", "0.8", 0.8, True),
    ]

    metrics = summarize_predictions(rows)

    assert metrics["calibration_slope"] == pytest.approx(1.1018, abs=0.01)


def test_calibration_slope_is_nan_with_single_class() -> None:
    rows = [
        ScoredBracket("run:1:a", "0.5", 0.2, False),
        ScoredBracket("run:1:a", "0.5", 0.8, False),
    ]

    metrics = summarize_predictions(rows)

    assert metrics["calibration_slope"] != metrics["calibration_slope"]


def test_reliability_bins_match_calibration_bins() -> None:
    rows = [
        ScoredBracket("run:1:a", "0.0", 0.0, False),
        ScoredBracket("run:1:a", "0.1", 0.1, True),
        ScoredBracket("run:1:a", "0.5", 0.5, True),
        ScoredBracket("run:1:a", "0.9", 0.9, False),
    ]

    bins = reliability_bins(rows, bins=2)

    assert [(item.lower, item.upper, item.count) for item in bins] == [
        (0.0, 0.5, 2),
        (0.5, 1.0, 2),
    ]
    assert bins[0].mean_probability == pytest.approx(0.05)
    assert bins[0].observed_rate == pytest.approx(0.5)
    assert bins[1].mean_probability == pytest.approx(0.7)
    assert bins[1].observed_rate == pytest.approx(0.5)


def test_reliability_bins_reject_invalid_probability() -> None:
    with pytest.raises(ValueError, match="out of range"):
        reliability_bins([ScoredBracket("run:1:a", "0.0", 1.1, False)])


def test_select_latest_runs_dedupes_per_station() -> None:
    target = date(2026, 11, 10)
    earlier = datetime(2026, 11, 10, 15, tzinfo=UTC)
    later = datetime(2026, 11, 10, 18, tzinfo=UTC)
    rows = [
        (1, earlier, "nowcast", target, 1, "KLAX"),
        (2, later, "nowcast", target, 1, "KLAX"),
        (3, earlier, "nowcast", target, 1, "KHOU"),
        (4, later, "ensemble", target, 1, "KLAX"),
        (5, later, "nowcast", target, 2, "KLAX"),
        (6, later, "nowcast", target, 1, "KLAX"),
    ]

    selected = select_latest_runs(rows)

    assert selected == {
        ("nowcast", target, 1, "KLAX"): 6,
        ("nowcast", target, 1, "KHOU"): 3,
        ("ensemble", target, 1, "KLAX"): 4,
        ("nowcast", target, 2, "KLAX"): 5,
    }
