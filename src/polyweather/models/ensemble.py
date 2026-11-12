"""Equal-weight probability blending for deterministic weather models."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from statistics import mean


def average_probabilities(
    probability_sets: Iterable[Mapping[str, float]],
) -> dict[str, float]:
    """Average several complete bracket ladders and renormalize.

    Every input must expose the same labels. Mixing partial ladders would make
    the resulting distribution silently incomparable with the market.
    """
    sets = tuple(probability_sets)
    if not sets:
        return {}
    labels = tuple(sets[0])
    expected = set(labels)
    for probabilities in sets[1:]:
        if set(probabilities) != expected:
            raise ValueError("probability ladders must have identical labels")
    blended = {label: mean(probabilities[label] for probabilities in sets) for label in labels}
    total = sum(blended.values())
    if total <= 0.0:
        return blended
    return {label: probability / total for label, probability in blended.items()}


def combine_probability_estimates(
    estimates: Iterable[Mapping[str, tuple[float, float]]],
) -> dict[str, tuple[float, float]]:
    """Blend probability/LCB pairs; the LCB is the conservative component minimum."""
    items = tuple(estimates)
    if not items:
        return {}
    labels = tuple(items[0])
    expected = set(labels)
    for estimate in items[1:]:
        if set(estimate) != expected:
            raise ValueError("probability ladders must have identical labels")
    probabilities = average_probabilities(
        [{label: value[0] for label, value in estimate.items()} for estimate in items],
    )
    return {
        label: (
            probabilities[label],
            min(estimate[label][1] for estimate in items),
        )
        for label in labels
    }


def combine_probability_bounds(
    estimates: Iterable[Mapping[str, tuple[float, float, float]]],
) -> dict[str, tuple[float, float, float]]:
    """Blend probability/LCB/UCB triples.

    The LCB is the conservative component minimum and the UCB the conservative
    maximum; this keeps both tails at least as wide as any component.
    """
    items = tuple(estimates)
    if not items:
        return {}
    labels = tuple(items[0])
    expected = set(labels)
    for estimate in items[1:]:
        if set(estimate) != expected:
            raise ValueError("probability ladders must have identical labels")
    probabilities = average_probabilities(
        [{label: value[0] for label, value in estimate.items()} for estimate in items],
    )
    return {
        label: (
            probabilities[label],
            min(estimate[label][1] for estimate in items),
            max(estimate[label][2] for estimate in items),
        )
        for label in labels
    }
