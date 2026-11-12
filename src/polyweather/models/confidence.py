"""Deterministic confidence bounds for empirical bracket probabilities."""

from __future__ import annotations

from statistics import NormalDist


def wilson_upper_bound(
    successes: int,
    trials: int,
    *,
    confidence: float = 0.95,
) -> float:
    """Return a one-sided Wilson score upper confidence bound.

    The companion of :func:`wilson_lower_bound`: per-bracket finite-sample
    uncertainty, not a simultaneous ladder bound. For a NO trade the
    conservative value is ``1 - upper``.
    """
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be in (0, 1)")
    if trials < 0:
        raise ValueError("trials must be non-negative")
    if not 0 <= successes <= trials:
        raise ValueError("successes must be between zero and trials")
    if trials == 0:
        return 1.0

    z = NormalDist().inv_cdf(confidence)
    probability = successes / trials
    denominator = 1.0 + z * z / trials
    center = (probability + z * z / (2.0 * trials)) / denominator
    spread = (
        z
        * (probability * (1.0 - probability) / trials + z * z / (4.0 * trials * trials)) ** 0.5
        / denominator
    )
    return min(1.0, max(0.0, center + spread))


def wilson_lower_bound(
    successes: int,
    trials: int,
    *,
    confidence: float = 0.95,
) -> float:
    """Return a one-sided Wilson score lower confidence bound.

    ``confidence`` is the one-sided level (95% by default), using
    ``z = inv_cdf(confidence)``. This is a per-bracket bound, not a
    simultaneous bound across a ladder: lower bounds are not expected to sum
    to one. It captures finite-sample uncertainty in the empirical residual
    distribution, not forecast bias or regime shift.
    """
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be in (0, 1)")
    if trials < 0:
        raise ValueError("trials must be non-negative")
    if not 0 <= successes <= trials:
        raise ValueError("successes must be between zero and trials")
    if trials == 0:
        return 0.0

    z = NormalDist().inv_cdf(confidence)
    probability = successes / trials
    denominator = 1.0 + z * z / trials
    center = (probability + z * z / (2.0 * trials)) / denominator
    spread = (
        z
        * (probability * (1.0 - probability) / trials + z * z / (4.0 * trials * trials)) ** 0.5
        / denominator
    )
    return min(1.0, max(0.0, center - spread))
