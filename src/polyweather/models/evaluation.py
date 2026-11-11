"""Evaluation-only helpers shared by backtest scripts."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from zoneinfo import ZoneInfo

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, BracketKind, Unit, Venue
from polyweather.domain.stations import require_station

FORWARD_TEST_START = date(2026, 11, 10)
"""First target date reserved for the blind forward test."""


def local_ladder(
    center: Decimal | int | float,
    *,
    radius: int = 8,
    width: int = 2,
) -> tuple[Bracket, ...]:
    """Build a contiguous synthetic °F ladder around a forecast.

    The ladder is symmetric around the integer part of ``center`` and includes
    open lower/upper tails, so every settlement value maps to a bracket. It is
    used for out-of-sample scoring, not for matching a live Polymarket ladder.
    """
    if radius < 0:
        raise ValueError("radius must be non-negative")
    if width < 1:
        raise ValueError("width must be positive")
    boundary = int(Decimal(str(center)).to_integral_value(rounding=ROUND_FLOOR))
    low = boundary - radius
    high = boundary + radius
    brackets: list[Bracket] = [
        Bracket(
            label=f"{low} or below",
            kind=BracketKind.LOWER_TAIL,
            low=None,
            high=Decimal(low) + Decimal("0.5"),
            unit=Unit.F,
        ),
    ]
    cursor = low + 1
    while cursor + width - 1 <= high:
        brackets.append(
            Bracket(
                label=f"{cursor}-{cursor + width - 1}",
                kind=BracketKind.CLOSED,
                low=Decimal(cursor) - Decimal("0.5"),
                high=Decimal(cursor + width) - Decimal("0.5"),
                unit=Unit.F,
                width=Decimal(width),
            ),
        )
        cursor += width
    brackets.append(
        Bracket(
            label=f"{cursor} or above",
            kind=BracketKind.UPPER_TAIL,
            low=Decimal(cursor) - Decimal("0.5"),
            high=None,
            unit=Unit.F,
        ),
    )
    return tuple(brackets)


def outcome_label(value: Decimal, brackets: tuple[Bracket, ...]) -> str | None:
    """Return the first bracket containing ``value``, if any."""
    for bracket in brackets:
        if bracket_contains(bracket, value):
            return bracket.label
    return None



def ranked_probability_score(
    probabilities: dict[str, float],
    outcome: str,
    labels: tuple[str, ...],
) -> float:
    """Return the ranked probability score over an ordered bracket ladder."""
    if outcome not in labels:
        raise ValueError(f"outcome {outcome!r} is not in the ladder")
    cumulative_model = 0.0
    cumulative_outcome = 0.0
    score = 0.0
    for label in labels:
        cumulative_model += probabilities.get(label, 0.0)
        if label == outcome:
            cumulative_outcome = 1.0
        score += (cumulative_model - cumulative_outcome) ** 2
    return score


def station_decision_cutoff(
    target_date: date,
    station_id: str,
    *,
    cutoff_hour: int = 15,
    grace_minutes: int = 15,
) -> datetime:
    """Return the cutoff for a persisted station id such as ``KNYC``.

    Persisted predictions may use the venue-qualified form
    ``polymarket_global:KNYC``; the bare ICAO form is treated as the global
    venue for backwards compatibility.
    """
    venue_value, separator, icao = station_id.partition(":")
    if not separator:
        venue_value, icao = Venue.POLYMARKET_GLOBAL.value, station_id
    station = require_station(Venue(venue_value), icao)
    return local_decision_cutoff(
        target_date,
        station.timezone,
        cutoff_hour=cutoff_hour,
        grace_minutes=grace_minutes,
    )


def local_decision_cutoff(
    target_date: date,
    timezone: str,
    *,
    cutoff_hour: int = 15,
    grace_minutes: int = 15,
) -> datetime:
    """Return the latest as-of accepted for a station's target decision.

    Temperature markets trade the local calendar day; 15:00 local is the
    nowcast decision cutoff used in evaluation. The grace window admits the
    scheduler's first persist a few minutes after the cutoff while rejecting
    later snapshots that could have seen additional observations.
    """
    if not 0 <= cutoff_hour <= 23:
        raise ValueError("cutoff_hour must be in 0..23")
    if grace_minutes < 0:
        raise ValueError("grace_minutes must be non-negative")
    cutoff = datetime.combine(
        target_date,
        time(cutoff_hour),
        tzinfo=ZoneInfo(timezone),
    )
    return cutoff + timedelta(minutes=grace_minutes)
