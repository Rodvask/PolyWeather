"""Canonical Polymarket weather event slugs and parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

WeatherKind = Literal["highest", "lowest"]

_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)

WEATHER_EVENT_SLUG_RE = re.compile(
    r"^(?P<kind>highest|lowest)-temperature-in-(?P<city>[a-z0-9-]+)-on-"
    r"(?P<month>january|february|march|april|may|june|july|august|september|october|november|december)-"
    r"(?P<day>\d{1,2})-(?P<year>\d{4})$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WeatherEventRef:
    kind: WeatherKind
    city_slug: str
    date: date


def weather_event_slug(kind: WeatherKind, city_slug: str, target_date: date) -> str:
    """Build the canonical Gamma event slug for a daily temperature market."""
    month = _MONTHS[target_date.month - 1]
    return f"{kind}-temperature-in-{city_slug}-on-{month}-{target_date.day}-{target_date.year}"


def parse_weather_event_slug(slug: str | None) -> WeatherEventRef | None:
    if not slug:
        return None
    match = WEATHER_EVENT_SLUG_RE.match(slug)
    if match is None:
        return None
    month = _MONTHS.index(match.group("month").lower()) + 1
    try:
        target_date = date(int(match.group("year")), month, int(match.group("day")))
    except ValueError:
        return None
    return WeatherEventRef(
        kind=match.group("kind").lower(),  # type: ignore[arg-type]
        city_slug=match.group("city").lower(),
        date=target_date,
    )


def is_weather_event_slug(slug: str | None) -> bool:
    return parse_weather_event_slug(slug) is not None
