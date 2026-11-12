from datetime import date
from decimal import Decimal

import pytest

from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.models import Unit
from polyweather.models.calibrate import (
    BetaCalibrator,
    IsotonicCalibrator,
    LadderTemperatureCalibrator,
    bracket_calibration_pairs,
    calibrate_probabilities,
    calibration_slope,
    calibration_window,
)


def test_isotonic_is_monotonic_and_merges_violators() -> None:
    calibrator = IsotonicCalibrator.fit(
        [(0.1, True), (0.2, False), (0.3, False), (0.8, True), (0.9, True)],
    )
    assert calibrator is not None
    predictions = [calibrator.predict(p) for p in (0.05, 0.25, 0.5, 0.85, 0.99)]
    assert predictions == sorted(predictions)
    assert predictions[0] == pytest.approx(1 / 3)
    assert predictions[-1] == pytest.approx(1.0)


def test_isotonic_requires_minimum_samples() -> None:
    assert IsotonicCalibrator.fit([(0.2, True), (0.8, False)], min_samples=3) is None


def test_isotonic_rejects_invalid_probability() -> None:
    with pytest.raises(ValueError):
        IsotonicCalibrator.fit([(1.2, True)])


def test_isotonic_predict_uses_lower_block_between_thresholds() -> None:
    calibrator = IsotonicCalibrator.fit([(0.2, False), (0.8, True)])
    assert calibrator is not None
    assert calibrator.predict(0.2) == pytest.approx(0.0)
    assert calibrator.predict(0.5) == pytest.approx(0.0)
    assert calibrator.predict(0.8) == pytest.approx(1.0)


def test_calibrate_probabilities_normalizes_and_clips() -> None:
    calibrator = IsotonicCalibrator.fit([(0.1, False), (0.8, True)])
    assert calibrator is not None
    calibrated = calibrate_probabilities({"low": 0.05, "high": 0.8}, calibrator)
    assert sum(calibrated.values()) == pytest.approx(1.0)
    assert 0.0 < calibrated["low"] < 1e-4
    assert calibrated["high"] > 0.9999


def test_calibrate_probabilities_clips_all_zero_blocks() -> None:
    calibrator = IsotonicCalibrator.fit([(0.1, False), (0.9, False)])
    assert calibrator is not None
    calibrated = calibrate_probabilities({"low": 0.2, "high": 0.8}, calibrator)
    assert sum(calibrated.values()) == pytest.approx(1.0)
    assert all(0.0 < probability < 1.0 for probability in calibrated.values())


def test_calibrate_probabilities_rejects_bad_epsilon() -> None:
    calibrator = IsotonicCalibrator.fit([(0.1, False), (0.9, True)])
    assert calibrator is not None
    with pytest.raises(ValueError):
        calibrate_probabilities({"low": 0.2, "high": 0.8}, calibrator, epsilon=0.0)


def test_beta_calibrator_fits_monotone_mapping() -> None:
    pairs = [
        (0.05, False),
        (0.1, False),
        (0.2, False),
        (0.3, False),
        (0.4, False),
        (0.6, True),
        (0.7, True),
        (0.8, True),
        (0.9, True),
        (0.95, True),
    ]
    calibrator = BetaCalibrator.fit(pairs)
    assert calibrator is not None
    assert calibrator.log_probability > 0.0
    assert calibrator.neg_log_complement > 0.0
    predictions = [calibrator.predict(probability) for probability in (0.0, 0.2, 0.5, 0.8, 1.0)]
    assert predictions == sorted(predictions)
    assert 0.0 <= predictions[0] < predictions[-1] <= 1.0


def test_beta_calibrator_requires_both_classes() -> None:
    assert BetaCalibrator.fit([(0.2, False), (0.8, False)]) is None
    assert BetaCalibrator.fit([(0.2, True), (0.8, True)]) is None


def test_beta_calibrator_requires_minimum_samples() -> None:
    assert BetaCalibrator.fit([(0.2, False), (0.8, True)], min_samples=3) is None


def test_beta_calibrator_rejects_invalid_probability() -> None:
    with pytest.raises(ValueError):
        BetaCalibrator.fit([(1.2, True), (0.2, False)])


def test_beta_calibration_normalizes_and_clips() -> None:
    calibrator = BetaCalibrator.fit(
        [(0.1, False), (0.2, False), (0.8, True), (0.9, True)],
    )
    assert calibrator is not None
    calibrated = calibrate_probabilities({"low": 0.05, "high": 0.8}, calibrator)
    assert sum(calibrated.values()) == pytest.approx(1.0)
    assert all(0.0 < probability < 1.0 for probability in calibrated.values())


def test_bracket_calibration_pairs_match_one_outcome() -> None:
    brackets = [
        parse_bracket_label("70°F or below", Unit.F),
        parse_bracket_label("71-72°F", Unit.F),
        parse_bracket_label("73°F or above", Unit.F),
    ]
    pairs = bracket_calibration_pairs(
        {"70°F or below": 0.1, "71-72°F": 0.7, "73°F or above": 0.2},
        brackets,
        Decimal("71.5"),
    )
    assert pairs == [(0.1, False), (0.7, True), (0.2, False)]


def test_calibration_window_expanding_excludes_target_and_future() -> None:
    pairs = [
        (date(2026, 1, 1), 0.2, False),
        (date(2026, 1, 2), 0.8, True),
        (date(2026, 1, 3), 0.4, False),
        (date(2026, 1, 4), 0.9, True),
    ]
    assert calibration_window(pairs, target_date=date(2026, 1, 3), window_days=0) == [
        (0.2, False),
        (0.8, True),
    ]


def test_calibration_window_rolling_bounds_are_inclusive() -> None:
    pairs = [
        (date(2026, 1, 1), 0.2, False),
        (date(2026, 1, 2), 0.8, True),
        (date(2026, 1, 3), 0.4, False),
        (date(2026, 1, 4), 0.9, True),
    ]
    assert calibration_window(pairs, target_date=date(2026, 1, 4), window_days=2) == [
        (0.8, True),
        (0.4, False),
    ]


def test_calibration_window_rejects_negative_days() -> None:
    with pytest.raises(ValueError):
        calibration_window([], target_date=date(2026, 1, 1), window_days=-1)


def test_calibration_slope_fits_overlapping_pairs() -> None:
    pairs = [(0.2, False), (0.4, True), (0.6, False), (0.8, True)]
    assert calibration_slope(pairs) == pytest.approx(1.1018, abs=0.01)


def test_calibration_slope_rejects_single_class() -> None:
    assert calibration_slope([(0.2, False), (0.8, False)]) is None


def test_temperature_identity_preserves_ladder() -> None:
    probabilities = {"low": 0.2, "mid": 0.5, "high": 0.3}
    calibrated = LadderTemperatureCalibrator(1.0).predict(probabilities)
    assert calibrated == pytest.approx(probabilities)
    assert sum(calibrated.values()) == pytest.approx(1.0)


def test_temperature_below_one_sharpens_and_above_one_smooths() -> None:
    probabilities = {"low": 0.2, "mid": 0.5, "high": 0.3}
    sharp = LadderTemperatureCalibrator(0.5).predict(probabilities)
    smooth = LadderTemperatureCalibrator(2.0).predict(probabilities)
    assert sharp["mid"] > probabilities["mid"]
    assert sharp["low"] < probabilities["low"]
    assert smooth["mid"] < probabilities["mid"]
    assert smooth["low"] > probabilities["low"]
    assert sum(sharp.values()) == pytest.approx(1.0)
    assert sum(smooth.values()) == pytest.approx(1.0)


def test_temperature_fit_learns_underconfidence() -> None:
    rows = [({"low": 0.4, "high": 0.6}, "high")] * 20
    calibrator = LadderTemperatureCalibrator.fit(rows)
    assert calibrator is not None
    assert calibrator.temperature < 1.0
    assert calibrator.predict({"low": 0.4, "high": 0.6})["high"] > 0.6


def test_temperature_fit_requires_minimum_samples() -> None:
    assert (
        LadderTemperatureCalibrator.fit(
            [({"low": 0.5, "high": 0.5}, "high")],
            min_samples=2,
        )
        is None
    )


def test_temperature_fit_rejects_unknown_outcome() -> None:
    with pytest.raises(ValueError):
        LadderTemperatureCalibrator.fit([({"low": 0.5, "high": 0.5}, "mid")])
