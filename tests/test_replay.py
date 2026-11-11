from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from polyweather.execution.replay import datetime_to_ns, quotes_from_ticks

START = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def test_datetime_to_ns_preserves_microseconds_and_offsets() -> None:
    value = datetime(2026, 11, 10, 14, 0, 0, 123456, tzinfo=timezone(timedelta(hours=2)))
    assert datetime_to_ns(value) == 1_794_312_000_123_456_000
    with pytest.raises(ValueError, match="timezone-aware"):
        datetime_to_ns(datetime(2026, 11, 10, 12, 0))


def test_quotes_from_ticks_sorts_and_keeps_last_duplicate() -> None:
    rows = [
        (
            START + timedelta(seconds=2),
            Decimal("0.52"),
            Decimal("0.54"),
            Decimal("10"),
            Decimal("12"),
        ),
        (START, Decimal("0.48"), Decimal("0.50"), Decimal("20"), Decimal("22")),
        (START, Decimal("0.49"), Decimal("0.51"), Decimal("21"), Decimal("23")),
    ]

    quotes = quotes_from_ticks(rows)

    assert len(quotes) == 2
    assert quotes[0].bid == Decimal("0.49")
    assert quotes[0].ask == Decimal("0.51")
    assert quotes[0].ts_ns < quotes[1].ts_ns


def test_quotes_from_ticks_rejects_unfillable_rows() -> None:
    with pytest.raises(ValueError, match="missing"):
        quotes_from_ticks(
            [(START, Decimal("0.49"), None, Decimal("10"), Decimal("10"))],
        )
    with pytest.raises(ValueError, match="non-positive"):
        quotes_from_ticks(
            [(START, Decimal("0.49"), Decimal("0.50"), Decimal("0"), Decimal("10"))],
        )
