from __future__ import annotations

from datetime import date

from polyweather.data.gamma import GammaEvent, parse_gamma_event
from scripts.backfill_closed_events import _event_target_date, _is_discovered_in_scope


def _event(slug: str, title: str, end_date: str) -> GammaEvent:
    return parse_gamma_event(
        {
            "id": slug,
            "slug": slug,
            "title": title,
            "active": False,
            "closed": True,
            "endDate": end_date,
            "markets": [],
        }
    )


def test_target_uses_slug_day_when_end_date_crosses_local_midnight() -> None:
    event = _event(
        "highest-temperature-in-nyc-on-may-12",
        "Highest temperature in NYC on May 12?",
        "2025-05-13T12:00:00Z",
    )
    assert _event_target_date(event) == date(2025, 5, 12)
    assert _is_discovered_in_scope(
        event,
        start=date(2025, 5, 12),
        end=date(2025, 5, 12),
        kinds={"highest"},
    )


def test_target_uses_reference_year_for_legacy_slug() -> None:
    event = _event(
        "highest-temperature-in-nyc-on-jan-26-2024",
        "Highest temperature in NYC on Jan 26?",
        "2025-01-26T12:00:00Z",
    )
    assert _event_target_date(event) == date(2025, 1, 26)


def test_boundary_range_excludes_event_with_later_slug_day() -> None:
    event = _event(
        "highest-temperature-in-nyc-on-may-13",
        "Highest temperature in NYC on May 13?",
        "2025-05-13T12:00:00Z",
    )
    assert _event_target_date(event) == date(2025, 5, 13)
    assert not _is_discovered_in_scope(
        event,
        start=date(2025, 5, 12),
        end=date(2025, 5, 12),
        kinds={"highest"},
    )
