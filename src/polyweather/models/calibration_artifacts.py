"""JSON artifacts for fitted probability-calibration layers."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from polyweather.models.calibrate import (
    BetaCalibrator,
    IsotonicCalibrator,
    LadderTemperatureCalibrator,
    ProbabilityCalibrator,
    calibrate_ladder,
    shrink_probabilities,
)

CALIBRATION_ARTIFACT_SCHEMA = 1
CALIBRATION_MODEL_FAMILY = "probability_calibration"
CALIBRATION_FAMILIES = frozenset({CALIBRATION_MODEL_FAMILY})
CALIBRATION_METHODS = frozenset({"temperature", "isotonic", "beta"})


@dataclass(frozen=True, slots=True)
class CalibrationArtifact:
    calibrator: ProbabilityCalibrator
    method: str
    model_version: str
    model_family: str
    data_cutoff: date
    config: dict[str, Any]
    sha256: str


def _calibrator_payload(
    calibrator: ProbabilityCalibrator,
) -> tuple[str, dict[str, object]]:
    if isinstance(calibrator, LadderTemperatureCalibrator):
        return "temperature", {"temperature": calibrator.temperature}
    if isinstance(calibrator, IsotonicCalibrator):
        return "isotonic", {
            "thresholds": list(calibrator.thresholds),
            "values": list(calibrator.values),
        }
    if isinstance(calibrator, BetaCalibrator):
        return "beta", {
            "intercept": calibrator.intercept,
            "log_probability": calibrator.log_probability,
            "neg_log_complement": calibrator.neg_log_complement,
        }
    raise TypeError(f"unsupported calibrator: {type(calibrator).__name__}")


def write_calibration_artifact(
    path: str | Path,
    *,
    calibrator: ProbabilityCalibrator,
    model_version: str,
    data_cutoff: date,
    config: dict[str, Any],
) -> str:
    """Write a canonical calibration artifact and return its SHA-256."""
    if not model_version.strip():
        raise ValueError("model_version must be non-empty")
    method, calibrator_payload = _calibrator_payload(calibrator)
    payload = {
        "artifact_schema": CALIBRATION_ARTIFACT_SCHEMA,
        "model_family": CALIBRATION_MODEL_FAMILY,
        "model_version": model_version,
        "data_cutoff": data_cutoff.isoformat(),
        "method": method,
        "config": config,
        "calibrator": calibrator_payload,
    }
    data = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _load_calibrator(method: object, data: object) -> ProbabilityCalibrator:
    if not isinstance(data, dict):
        raise ValueError("artifact calibrator must be an object")
    if method == "temperature":
        return LadderTemperatureCalibrator(float(data["temperature"]))
    if method == "isotonic":
        thresholds = tuple(float(value) for value in data["thresholds"])
        values = tuple(float(value) for value in data["values"])
        if not thresholds or len(thresholds) != len(values):
            raise ValueError("isotonic thresholds and values must be non-empty and aligned")
        if any(
            not 0.0 <= value <= 1.0
            for value in (*thresholds, *values)
        ):
            raise ValueError("isotonic values must be in [0, 1]")
        if any(left > right for left, right in zip(thresholds, thresholds[1:], strict=False)):
            raise ValueError("isotonic thresholds must be sorted")
        return IsotonicCalibrator(thresholds=thresholds, values=values)
    if method == "beta":
        return BetaCalibrator(
            intercept=float(data["intercept"]),
            log_probability=float(data["log_probability"]),
            neg_log_complement=float(data["neg_log_complement"]),
        )
    raise ValueError(f"unsupported calibration method: {method!r}")


def load_calibration_artifact(
    path: str | Path,
    *,
    allowed_families: Iterable[str] = CALIBRATION_FAMILIES,
) -> CalibrationArtifact:
    source = Path(path)
    raw = source.read_bytes()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("calibration artifact must be a JSON object")
    if payload.get("artifact_schema") != CALIBRATION_ARTIFACT_SCHEMA:
        raise ValueError(
            f"unsupported artifact schema: {payload.get('artifact_schema')!r}",
        )
    family = payload.get("model_family")
    if family not in frozenset(allowed_families):
        raise ValueError(f"unsupported model family: {family!r}")
    model_version = str(payload.get("model_version") or "")
    if not model_version:
        raise ValueError("artifact has no model_version")
    method = payload.get("method")
    if method not in CALIBRATION_METHODS:
        raise ValueError(f"unsupported calibration method: {method!r}")
    calibrator = _load_calibrator(method, payload.get("calibrator"))
    config = dict(payload.get("config") or {})
    return CalibrationArtifact(
        calibrator=calibrator,
        method=str(method),
        model_version=model_version,
        model_family=str(family),
        data_cutoff=date.fromisoformat(payload["data_cutoff"]),
        config=config,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def apply_calibration(
    estimates: Mapping[str, tuple[float, float, float]],
    calibrator: ProbabilityCalibrator,
    *,
    shrinkage: float = 1.0,
) -> dict[str, tuple[float, float, float]]:
    """Calibrate point probabilities and keep bounds enclosing the new point.

    The original bounds are retained as the uncertainty envelope. If the
    calibrated point falls outside them, the nearest bound is widened; the
    result always satisfies ``0 <= lcb <= p <= ucb <= 1``. ``shrinkage``
    blends the calibrated ladder toward the raw ladder before clipping.
    """
    if not estimates:
        return {}
    raw = {label: float(values[0]) for label, values in estimates.items()}
    calibrated = calibrate_ladder(raw, calibrator)
    if shrinkage != 1.0:
        calibrated = shrink_probabilities(calibrated, raw, weight=shrinkage)
    if set(calibrated) != set(raw):
        raise ValueError("calibrator changed the bracket-label set")
    result: dict[str, tuple[float, float, float]] = {}
    for label, (_, lcb, ucb) in estimates.items():
        point = min(max(float(calibrated[label]), 0.0), 1.0)
        lower = min(max(float(lcb), 0.0), point)
        upper = max(min(float(ucb), 1.0), point)
        result[label] = (point, lower, upper)
    return result
