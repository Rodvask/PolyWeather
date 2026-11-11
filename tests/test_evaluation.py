from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from polyweather.models.evaluation import (
    local_decision_cutoff,
    local_ladder,
    outcome_label,
    ranked_probability_score,
    station_decision_cutoff,
)


def test_local_ladder_covers_extremes_and_center() -> None:
    brackets = local_ladder(Decimal("70.9"))
    labels = [bracket.label for bracket in brackets]
    assert len(labels) == len(set(labels))
    assert outcome_label(Decimal("-100"), brackets) == labels[0]
    assert outcome_label(Decimal("200"), brackets) == labels[-1]
    center = outcome_label(Decimal("70"), brackets)
    assert center is not None
    assert center in labels
    assert not center.endswith("or below")
    assert not center.endswith("or above")


def test_local_ladder_rejects_invalid_geometry() -> None:
    with pytest.raises(ValueError):
        local_ladder(70, radius=-1)
    with pytest.raises(ValueError):
        local_ladder(70, width=0)


def test_ranked_probability_score_rewards_sharp_correct_forecast() -> None:
    labels = ("low", "mid", "high")
    assert ranked_probability_score({"low": 0.0, "mid": 1.0, "high": 0.0}, "mid", labels) == 0.0
    assert ranked_probability_score(
        {"low": 0.5, "mid": 0.5, "high": 0.0},
        "low",
        labels,
    ) == pytest.approx(0.25)


def test_ranked_probability_score_rejects_unknown_outcome() -> None:
    with pytest.raises(ValueError):
        ranked_probability_score({"low": 0.5, "high": 0.5}, "mid", ("low", "high"))


def test_local_decision_cutoff_uses_station_timezone_and_grace() -> None:
    cutoff = local_decision_cutoff(
        date(2026, 11, 10),
        "America/Los_Angeles",
        cutoff_hour=15,
        grace_minutes=15,
    )

    assert cutoff == datetime(
        2026,
        11,
        10,
        15,
        15,
        tzinfo=ZoneInfo("America/Los_Angeles"),
    )


def test_local_decision_cutoff_rejects_invalid_window() -> None:
    with pytest.raises(ValueError):
        local_decision_cutoff(date(2026, 11, 10), "UTC", cutoff_hour=24)
    with pytest.raises(ValueError):
        local_decision_cutoff(date(2026, 11, 10), "UTC", grace_minutes=-1)


def test_station_decision_cutoff_accepts_bare_and_venue_qualified_ids() -> None:
    bare = station_decision_cutoff(date(2026, 11, 10), "KLAX")
    qualified = station_decision_cutoff(
        date(2026, 11, 10),
        "polymarket_global:KLAX",
    )

    assert bare == qualified == datetime(
        2026,
        11,
        10,
        15,
        15,
        tzinfo=ZoneInfo("America/Los_Angeles"),
    )
