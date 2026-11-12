from datetime import date
from pathlib import Path

import pytest

from polyweather.models.calibrate import (
    BetaCalibrator,
    IsotonicCalibrator,
    LadderTemperatureCalibrator,
    blend_logit_ladders,
    shrink_probabilities,
)
from polyweather.models.calibration_artifacts import (
    CALIBRATION_MODEL_FAMILY,
    apply_calibration,
    load_calibration_artifact,
    write_calibration_artifact,
)


def _write(tmp_path: Path, calibrator: object, *, version: str = "cal-test") -> Path:
    path = tmp_path / "calibration.json"
    write_calibration_artifact(
        path,
        calibrator=calibrator,
        model_version=version,
        data_cutoff=date(2026, 11, 9),
        config={
            "base_model_family": "equal_weight_residual_ensemble",
            "lead_days": 1,
            "method": "test",
        },
    )
    return path


def test_temperature_artifact_round_trip(tmp_path: Path) -> None:
    source = LadderTemperatureCalibrator(0.75)
    artifact = load_calibration_artifact(_write(tmp_path, source))
    assert artifact.model_family == CALIBRATION_MODEL_FAMILY
    assert artifact.model_version == "cal-test"
    assert artifact.data_cutoff == date(2026, 11, 9)
    assert artifact.method == "temperature"
    assert isinstance(artifact.calibrator, LadderTemperatureCalibrator)
    assert artifact.calibrator.temperature == pytest.approx(0.75)
    assert artifact.sha256


def test_isotonic_artifact_round_trip(tmp_path: Path) -> None:
    source = IsotonicCalibrator.fit([(0.2, False), (0.8, True)])
    assert source is not None
    artifact = load_calibration_artifact(_write(tmp_path, source))
    assert artifact.method == "isotonic"
    assert isinstance(artifact.calibrator, IsotonicCalibrator)
    assert artifact.calibrator.predict(0.5) == pytest.approx(source.predict(0.5))


def test_beta_artifact_round_trip(tmp_path: Path) -> None:
    source = BetaCalibrator.fit([(0.1, False), (0.9, True)])
    assert source is not None
    artifact = load_calibration_artifact(_write(tmp_path, source))
    assert artifact.method == "beta"
    assert isinstance(artifact.calibrator, BetaCalibrator)
    assert artifact.calibrator.predict(0.5) == pytest.approx(source.predict(0.5))


def test_apply_calibration_keeps_bounds_enclosing_point() -> None:
    source = IsotonicCalibrator.fit([(0.2, False), (0.8, True)])
    assert source is not None
    calibrated = apply_calibration(
        {
            "low": (0.2, 0.15, 0.25),
            "mid": (0.5, 0.45, 0.55),
            "high": (0.8, 0.75, 0.85),
        },
        source,
    )
    assert sum(point for point, _, _ in calibrated.values()) == pytest.approx(1.0)
    for point, lower, upper in calibrated.values():
        assert 0.0 <= lower <= point <= upper <= 1.0


def test_load_rejects_non_object(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("[]")
    with pytest.raises(ValueError):
        load_calibration_artifact(path)


def test_shrink_probabilities_interpolates_and_normalizes() -> None:
    raw = {"low": 0.7, "high": 0.3}
    calibrated = {"low": 0.9, "high": 0.1}
    half = shrink_probabilities(calibrated, raw, weight=0.5)
    assert half["low"] == pytest.approx(0.8)
    assert sum(half.values()) == pytest.approx(1.0)
    assert shrink_probabilities(calibrated, raw, weight=0.0) == raw
    assert shrink_probabilities(calibrated, raw, weight=1.0) == calibrated


def test_apply_calibration_shrinkage_returns_raw_at_zero() -> None:
    source = IsotonicCalibrator.fit([(0.2, False), (0.8, True)])
    assert source is not None
    estimates = {
        "low": (0.2, 0.15, 0.25),
        "mid": (0.5, 0.45, 0.55),
        "high": (0.8, 0.75, 0.85),
    }
    shrunk = apply_calibration(estimates, source, shrinkage=0.0)
    for label, (point, lower, upper) in shrunk.items():
        assert point == pytest.approx(estimates[label][0])
        assert lower <= point <= upper


def test_blend_logit_ladders_endpoints_and_mismatch() -> None:
    model = {"low": 0.7, "high": 0.3}
    market = {"low": 0.4, "high": 0.6}
    assert blend_logit_ladders(model, market, market_weight=0.0) == pytest.approx(model)
    assert blend_logit_ladders(model, market, market_weight=1.0) == pytest.approx(market)
    assert blend_logit_ladders(model, {"other": 1.0}, market_weight=0.5) is None
