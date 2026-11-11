import pytest

from polyweather.models.ensemble import average_probabilities


def test_average_probabilities_preserves_labels_and_normalizes() -> None:
    blended = average_probabilities(
        [
            {"low": 0.2, "mid": 0.5, "high": 0.3},
            {"low": 0.4, "mid": 0.4, "high": 0.2},
        ],
    )
    assert blended == pytest.approx({"low": 0.3, "mid": 0.45, "high": 0.25})
    assert sum(blended.values()) == pytest.approx(1.0)


def test_average_probabilities_rejects_partial_ladders() -> None:
    with pytest.raises(ValueError):
        average_probabilities([{"low": 0.4, "high": 0.6}, {"low": 0.5}])


def test_average_probabilities_empty() -> None:
    assert average_probabilities([]) == {}
