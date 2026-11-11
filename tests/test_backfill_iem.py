from __future__ import annotations

from datetime import date

from scripts.backfill_iem import _recent_bounds


def test_recent_bounds_end_today_covers_local_tail() -> None:
    assert _recent_bounds(date(2026, 11, 11), 3) == (
        date(2026, 11, 8),
        date(2026, 11, 11),
    )
