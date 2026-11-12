from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from polyweather.data.gamma import GammaEvent, parse_gamma_event
from scripts import collect
from scripts.collect import _select_events


def _event(slug: str) -> GammaEvent:
    return parse_gamma_event(
        {
            "id": slug,
            "slug": slug,
            "title": slug,
            "markets": [],
        }
    )


def test_select_events_uses_nearest_highest_by_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            current = cls(2026, 11, 10, 12, tzinfo=UTC)
            return current if tz is not None else current.replace(tzinfo=None)

    monkeypatch.setattr(collect, "datetime", FrozenDatetime)
    events = (
        _event("highest-temperature-in-los-angeles-on-november-12-2026"),
        _event("highest-temperature-in-los-angeles-on-november-10-2026"),
        _event("lowest-temperature-in-los-angeles-on-november-10-2026"),
        _event("highest-temperature-in-houston-on-november-10-2026"),
    )

    selected = _select_events(events, target_date=None, kinds={"highest"})

    assert selected[("los-angeles", "highest")][0].slug == (
        "highest-temperature-in-los-angeles-on-november-10-2026"
    )
    assert selected[("houston", "highest")][0].slug == (
        "highest-temperature-in-houston-on-november-10-2026"
    )
    assert ("los-angeles", "lowest") not in selected


def test_select_events_keeps_both_versions_for_same_date() -> None:
    events = (
        _event("highest-temperature-in-los-angeles-on-november-10-2026"),
        _event("polyv2-highest-temperature-in-los-angeles-on-november-10-2026"),
    )
    selected = _select_events(events, target_date=date(2026, 11, 10), kinds={"highest"})
    assert [event.slug for event in selected[("los-angeles", "highest")]] == [
        "polyv2-highest-temperature-in-los-angeles-on-november-10-2026",
        "highest-temperature-in-los-angeles-on-november-10-2026",
    ]


def test_select_events_filters_exact_target_and_both_kinds() -> None:
    events = (
        _event("highest-temperature-in-los-angeles-on-november-10-2026"),
        _event("lowest-temperature-in-los-angeles-on-november-10-2026"),
        _event("highest-temperature-in-los-angeles-on-november-11-2026"),
    )

    selected = _select_events(
        events,
        target_date=date(2026, 11, 10),
        kinds={"highest", "lowest"},
    )

    assert set(selected) == {
        ("los-angeles", "highest"),
        ("los-angeles", "lowest"),
    }
    assert selected[("los-angeles", "highest")][0].slug.endswith("november-10-2026")
    assert selected[("los-angeles", "lowest")][0].slug.endswith("november-10-2026")
