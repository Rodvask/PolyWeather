import pytest

from polyweather.models.confidence import wilson_lower_bound, wilson_upper_bound


def test_wilson_lower_bound_known_case() -> None:
    lower = wilson_lower_bound(50, 100)
    assert lower == pytest.approx(0.4189, abs=1e-4)
    assert lower < 0.5
    assert wilson_lower_bound(0, 100) == 0.0
    assert 0.0 < wilson_lower_bound(100, 100) < 1.0


def test_wilson_lower_bound_without_trials() -> None:
    assert wilson_lower_bound(0, 0) == 0.0


def test_wilson_lower_bound_rejects_invalid_counts() -> None:
    with pytest.raises(ValueError):
        wilson_lower_bound(-1, 10)
    with pytest.raises(ValueError):
        wilson_lower_bound(11, 10)
    with pytest.raises(ValueError):
        wilson_lower_bound(0, -1)


def test_wilson_lower_bound_rejects_invalid_confidence() -> None:
    with pytest.raises(ValueError):
        wilson_lower_bound(5, 10, confidence=0.0)
    with pytest.raises(ValueError):
        wilson_lower_bound(5, 10, confidence=1.0)


def test_wilson_upper_bound_is_companion_of_lower() -> None:
    upper = wilson_upper_bound(50, 100)
    assert upper == pytest.approx(0.5811, abs=1e-4)
    assert upper > 0.5
    assert wilson_upper_bound(0, 100) > 0.0
    assert wilson_upper_bound(100, 100) == 1.0
    assert wilson_upper_bound(0, 0) == 1.0


def test_wilson_upper_bound_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        wilson_upper_bound(-1, 10)
    with pytest.raises(ValueError):
        wilson_upper_bound(11, 10)
    with pytest.raises(ValueError):
        wilson_upper_bound(5, 10, confidence=1.0)
