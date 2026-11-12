from __future__ import annotations

import pytest

from scripts.backfill_prices import _price_health_status


@pytest.mark.parametrize(
    ("has_data", "failures", "expected"),
    [
        (True, 0, "ok"),
        (True, 1, "degraded"),
        (False, 0, "degraded"),
        (False, 3, "degraded"),
    ],
)
def test_price_health_requires_data_and_no_failures(
    has_data: bool,
    failures: int,
    expected: str,
) -> None:
    assert _price_health_status(has_data=has_data, failures=failures) == expected
