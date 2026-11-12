"""Out-of-sample probability calibration for bracket forecasts."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from math import exp, isfinite, log
from typing import Protocol

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket


class ProbabilityCalibrator(Protocol):
    """A fitted map from an uncalibrated probability to a calibrated one."""

    def predict(self, probability: float) -> float:
        """Return the calibrated probability."""
        ...


@dataclass(frozen=True, slots=True)
class LadderTemperatureCalibrator:
    """Temperature scaling for a complete bracket ladder.

    A single positive temperature divides the logits before the softmax. Values
    below one sharpen an under-confident ladder, values above one smooth an
    over-confident one, and one is the identity. The temperature is fitted by
    minimizing the mean log loss over complete prior ladders; no target outcome
    enters the fit.
    """

    temperature: float

    def __post_init__(self) -> None:
        if not isfinite(self.temperature) or self.temperature <= 0.0:
            raise ValueError("temperature must be finite and positive")

    @classmethod
    def fit(
        cls,
        rows: Iterable[tuple[Mapping[str, float], str]],
        *,
        min_samples: int = 1,
        grid: tuple[float, ...] | None = None,
    ) -> LadderTemperatureCalibrator | None:
        """Fit the temperature on prior ``(probabilities, outcome)`` ladders."""
        if min_samples < 1:
            raise ValueError("min_samples must be positive")
        candidates = grid or tuple(0.4 + 0.05 * index for index in range(33))
        if not candidates or any(
            not isfinite(value) or value <= 0.0 for value in candidates
        ):
            raise ValueError("grid must contain finite positive temperatures")
        prepared: list[tuple[dict[str, float], str]] = []
        for probabilities, outcome in rows:
            if not probabilities:
                raise ValueError("probabilities must not be empty")
            if outcome not in probabilities:
                raise ValueError("outcome must be one of the ladder labels")
            if any(
                not isfinite(probability) or probability < 0.0
                for probability in probabilities.values()
            ):
                raise ValueError("probabilities must be finite and non-negative")
            if sum(probabilities.values()) <= 0.0:
                raise ValueError("probabilities must have positive mass")
            prepared.append((dict(probabilities), outcome))
        if len(prepared) < min_samples:
            return None

        def loss(temperature: float) -> float:
            return sum(
                -log(
                    max(
                        _temperature_scale(probabilities, temperature)[outcome],
                        1e-12,
                    )
                )
                for probabilities, outcome in prepared
            ) / len(prepared)

        best = min(
            candidates,
            key=lambda temperature: (
                loss(temperature),
                abs(temperature - 1.0),
                temperature,
            ),
        )
        return cls(best)

    def predict(self, probabilities: Mapping[str, float]) -> dict[str, float]:
        """Return the temperature-scaled and renormalized ladder."""
        return _temperature_scale(probabilities, self.temperature)


def _temperature_scale(
    probabilities: Mapping[str, float],
    temperature: float,
) -> dict[str, float]:
    if not probabilities:
        return {}
    if not isfinite(temperature) or temperature <= 0.0:
        raise ValueError("temperature must be finite and positive")
    logits = {
        label: log(max(probability, 1e-12)) / temperature
        for label, probability in probabilities.items()
    }
    maximum = max(logits.values())
    exponentials = {
        label: exp(logit - maximum) for label, logit in logits.items()
    }
    total = sum(exponentials.values())
    if total <= 0.0:
        return dict(probabilities)
    return {label: value / total for label, value in exponentials.items()}


@dataclass(frozen=True, slots=True)
class IsotonicCalibrator:
    """Monotone step calibration map fitted with PAVA.

    PAVA is deliberately simple: with many binary bracket observations and
    scarce independent market outcomes, non-parametric calibration is less
    fragile than fitting a separate parametric model per station and bracket.
    """

    thresholds: tuple[float, ...]
    values: tuple[float, ...]

    @classmethod
    def fit(
        cls,
        pairs: Iterable[tuple[float, bool]],
        *,
        min_samples: int = 1,
    ) -> IsotonicCalibrator | None:
        if min_samples < 1:
            raise ValueError("min_samples must be positive")
        grouped: list[list[float]] = []
        for probability, outcome in sorted(pairs, key=lambda pair: pair[0]):
            if not 0.0 <= probability <= 1.0:
                raise ValueError("probabilities must be in [0, 1]")
            label = float(bool(outcome))
            if grouped and probability == grouped[-1][0]:
                grouped[-1][1] += label
                grouped[-1][2] += 1.0
            else:
                grouped.append([probability, label, 1.0])
        if sum(group[2] for group in grouped) < min_samples:
            return None

        # Pool adjacent violators. Each block is [label_sum, count, max_p].
        stack: list[list[float]] = []
        for probability, label_sum, count in grouped:
            block = [label_sum, count, probability]
            while stack and stack[-1][0] / stack[-1][1] > block[0] / block[1]:
                previous = stack.pop()
                block[0] += previous[0]
                block[1] += previous[1]
            stack.append(block)

        return cls(
            thresholds=tuple(block[2] for block in stack),
            values=tuple(block[0] / block[1] for block in stack),
        )

    def predict(self, probability: float) -> float:
        if not self.thresholds:
            raise ValueError("calibrator is empty")
        index = bisect_right(self.thresholds, probability) - 1
        if index < 0:
            index = 0
        return self.values[index]


@dataclass(frozen=True, slots=True)
class BetaCalibrator:
    """Three-parameter beta calibration fitted by ridge-penalized logistic regression.

    The fitted map is ``sigmoid(a + b * log(p) + c * -log(1 - p))``.  With
    ``(a, b, c) = (0, 1, 1)`` it is the identity, so the fit starts from the
    uncalibrated probabilities and only moves when the data supports it.  The
    two slope coefficients are constrained to be positive to preserve the
    monotonic direction of the calibration map.
    """

    intercept: float
    log_probability: float
    neg_log_complement: float

    @classmethod
    def fit(
        cls,
        pairs: Iterable[tuple[float, bool]],
        *,
        min_samples: int = 1,
        l2: float = 1e-6,
    ) -> BetaCalibrator | None:
        if min_samples < 1:
            raise ValueError("min_samples must be positive")
        if l2 < 0.0:
            raise ValueError("l2 must be non-negative")

        rows: list[tuple[tuple[float, float, float], float]] = []
        positives = 0
        for probability, outcome in pairs:
            probability = float(probability)
            if not 0.0 <= probability <= 1.0:
                raise ValueError("probabilities must be in [0, 1]")
            clipped = min(max(probability, 1e-6), 1.0 - 1e-6)
            label = 1.0 if outcome else 0.0
            positives += int(bool(outcome))
            rows.append(((1.0, log(clipped), -log(1.0 - clipped)), label))
        if len(rows) < min_samples or positives == 0 or positives == len(rows):
            return None

        coefficients = [0.0, 1.0, 1.0]
        for _ in range(100):
            gradient = [0.0, 0.0, 0.0]
            hessian = [[l2 if row == column else 0.0 for column in range(3)] for row in range(3)]
            for features, label in rows:
                intercept, log_p, neg_log_q = features
                eta = (
                    coefficients[0] * intercept
                    + coefficients[1] * log_p
                    + coefficients[2] * neg_log_q
                )
                mean = _sigmoid(eta)
                residual = label - mean
                weight = max(mean * (1.0 - mean), 1e-9)
                for left in range(3):
                    gradient[left] += features[left] * residual
                    for right in range(3):
                        hessian[left][right] += weight * features[left] * features[right]
            for index in range(3):
                gradient[index] -= l2 * coefficients[index]
            delta = _solve3(hessian, gradient)
            if delta is None:
                return None
            coefficients = [value + step for value, step in zip(coefficients, delta, strict=True)]
            if max(abs(step) for step in delta) < 1e-9:
                break

        if not all(isfinite(value) for value in coefficients):
            return None
        if coefficients[1] <= 0.0 or coefficients[2] <= 0.0:
            return None
        return cls(
            intercept=coefficients[0],
            log_probability=coefficients[1],
            neg_log_complement=coefficients[2],
        )

    def predict(self, probability: float) -> float:
        if not 0.0 <= probability <= 1.0:
            raise ValueError("probability must be in [0, 1]")
        clipped = min(max(probability, 1e-9), 1.0 - 1e-9)
        eta = (
            self.intercept
            + self.log_probability * log(clipped)
            - self.neg_log_complement * log(1.0 - clipped)
        )
        return _sigmoid(eta)


def calibration_slope(
    pairs: Iterable[tuple[float, bool]],
    *,
    l2: float = 1e-9,
) -> float | None:
    """Fit ``logit(y) = a + b * logit(p)`` and return the slope ``b``.

    A value near 1 means the probabilities are calibrated; below 1 means they
    are over-confident and above 1 under-confident. Returns ``None`` when both
    outcomes are not present or the fit is singular.
    """
    if l2 < 0.0:
        raise ValueError("l2 must be non-negative")
    rows: list[tuple[float, float]] = []
    positives = 0
    for probability, outcome in pairs:
        probability = float(probability)
        if not 0.0 <= probability <= 1.0:
            raise ValueError("probabilities must be in [0, 1]")
        clipped = min(max(probability, 1e-6), 1.0 - 1e-6)
        x = log(clipped / (1.0 - clipped))
        label = 1.0 if outcome else 0.0
        positives += int(bool(outcome))
        rows.append((x, label))
    if not rows or positives == 0 or positives == len(rows):
        return None

    intercept = 0.0
    slope = 1.0
    for _ in range(100):
        grad_intercept = 0.0
        grad_slope = 0.0
        h_ii = l2
        h_is = 0.0
        h_ss = l2
        for x, label in rows:
            eta = intercept + slope * x
            mean = _sigmoid(eta)
            weight = max(mean * (1.0 - mean), 1e-12)
            residual = label - mean
            grad_intercept += residual
            grad_slope += x * residual
            h_ii += weight
            h_is += weight * x
            h_ss += weight * x * x
        grad_intercept -= l2 * intercept
        grad_slope -= l2 * slope
        determinant = h_ii * h_ss - h_is * h_is
        if abs(determinant) < 1e-18:
            return None
        delta_intercept = (grad_intercept * h_ss - grad_slope * h_is) / determinant
        delta_slope = (grad_slope * h_ii - grad_intercept * h_is) / determinant
        intercept += delta_intercept
        slope += delta_slope
        if max(abs(delta_intercept), abs(delta_slope)) < 1e-9:
            break
    if not isfinite(slope):
        return None
    return slope


def _sigmoid(value: float) -> float:
    if value >= 0.0:
        return 1.0 / (1.0 + exp(-value))
    exponent = exp(value)
    return exponent / (1.0 + exponent)


def _logit(probability: float) -> float:
    clipped = min(max(float(probability), 1e-9), 1.0 - 1e-9)
    return log(clipped / (1.0 - clipped))


def blend_logit_ladders(
    model_probabilities: Mapping[str, float],
    market_probabilities: Mapping[str, float],
    *,
    market_weight: float,
) -> dict[str, float] | None:
    """Blend two complete ladders in logit space and renormalize."""
    if not 0.0 <= market_weight <= 1.0:
        raise ValueError("market_weight must be in [0, 1]")
    if set(model_probabilities) != set(market_probabilities):
        return None
    if not model_probabilities:
        return None
    blended = {
        label: _sigmoid(
            (1.0 - market_weight) * _logit(probability)
            + market_weight * _logit(market_probabilities[label])
        )
        for label, probability in model_probabilities.items()
    }
    total = sum(blended.values())
    if total <= 0.0:
        return None
    return {label: probability / total for label, probability in blended.items()}


def _solve3(
    matrix: list[list[float]],
    vector: list[float],
) -> list[float] | None:
    augmented = [[*matrix[row], vector[row]] for row in range(3)]
    for column in range(3):
        pivot = max(range(column, 3), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        for index in range(column, 4):
            augmented[column][index] /= divisor
        for row in range(3):
            if row == column:
                continue
            factor = augmented[row][column]
            for index in range(column, 4):
                augmented[row][index] -= factor * augmented[column][index]
    return [augmented[row][3] for row in range(3)]


def calibration_window(
    pairs: Iterable[tuple[date, float, bool]],
    *,
    target_date: date,
    window_days: int,
) -> list[tuple[float, bool]]:
    """Return prior dated pairs inside the rolling window.

    ``window_days=0`` keeps the expanding window (all prior pairs). Positive
    values keep pairs from ``target_date - window_days`` up to, but not
    including, ``target_date``. The target date is always excluded so a label
    cannot leak into its own calibration fit.
    """
    if window_days < 0:
        raise ValueError("window_days must be non-negative")
    start = target_date - timedelta(days=window_days)
    return [
        (probability, bool(outcome))
        for observed_date, probability, outcome in pairs
        if observed_date < target_date and (window_days == 0 or observed_date >= start)
    ]


def calibrate_probabilities(
    probabilities: Mapping[str, float],
    calibrator: ProbabilityCalibrator,
    *,
    epsilon: float = 1e-6,
) -> dict[str, float]:
    """Calibrate and normalize a complete ladder without exact 0 or 1.

    PAVA block means can be exactly 0 or 1. A single event at an unlucky zero
    block would otherwise dominate log loss, so each calibrated probability is
    clipped before renormalization.
    """
    if not 0.0 < epsilon < 0.5:
        raise ValueError("epsilon must be in (0, 0.5)")
    scaled = {
        label: min(max(calibrator.predict(probability), epsilon), 1.0 - epsilon)
        for label, probability in probabilities.items()
    }
    total = sum(scaled.values())
    if total <= 0.0:
        return dict(probabilities)
    return {label: probability / total for label, probability in scaled.items()}


def shrink_probabilities(
    calibrated: Mapping[str, float],
    raw: Mapping[str, float],
    *,
    weight: float,
) -> dict[str, float]:
    """Blend a calibrated ladder toward the raw ladder and renormalize.

    ``weight=0`` returns the raw ladder, ``weight=1`` the calibrated ladder.
    Shrinkage reduces the variance of an unstable calibration map at the cost
    of leaving some miscalibration in place.
    """
    if not 0.0 <= weight <= 1.0:
        raise ValueError("weight must be in [0, 1]")
    if set(calibrated) != set(raw):
        raise ValueError("calibrated and raw ladders must share labels")
    if not raw:
        return {}
    if weight == 0.0:
        return dict(raw)
    if weight == 1.0:
        return dict(calibrated)
    blended = {
        label: (1.0 - weight) * float(raw[label])
        + weight * float(calibrated[label])
        for label in raw
    }
    total = sum(blended.values())
    if total <= 0.0:
        return dict(raw)
    return {label: probability / total for label, probability in blended.items()}


def calibrate_ladder(
    probabilities: Mapping[str, float],
    calibrator: ProbabilityCalibrator,
) -> dict[str, float]:
    """Apply a ladder or binary calibrator to a complete bracket ladder.

    A temperature calibrator rescales all logits together; binary calibrators
    (isotonic/beta) are applied per bracket and the result is renormalized.
    """
    if isinstance(calibrator, LadderTemperatureCalibrator):
        scaled = calibrator.predict(probabilities)
        return {
            label: min(max(probability, 0.0), 1.0)
            for label, probability in scaled.items()
        }
    return calibrate_probabilities(probabilities, calibrator)


def bracket_calibration_pairs(
    probabilities: Mapping[str, float],
    brackets: Iterable[Bracket],
    observed_f: Decimal,
) -> list[tuple[float, bool]]:
    """Build binary calibration samples for one complete bracket ladder."""
    pairs: list[tuple[float, bool]] = []
    for bracket in brackets:
        probability = probabilities.get(bracket.label)
        if probability is not None:
            pairs.append((probability, bracket_contains(bracket, observed_f)))
    return pairs
