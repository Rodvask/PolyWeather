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
    r"^(?P<protocol>polyv2-)?(?P<kind>highest|lowest)-temperature-"
    r"(?:(?:atomic-)?in)-(?P<city>[a-z0-9-]+)-on-"
    r"(?P<month>january|february|march|april|may|june|july|august|september|october|november|december)-"
    r"(?P<day>\d{1,2})-(?P<year>\d{4})$",
    re.IGNORECASE,
)

# 2025 events predate the canonical full-month/4-digit-year slugs. Examples:
# ``...-on-jan-22``, ``...-on-jan-23-25``, ``...-on-jan-26-2024`` and
# ``...-new-york-city-on-jan-26``. The target year comes from the event's
# ``endDate``; the slug year, when present, can be stale.
LEGACY_WEATHER_EVENT_SLUG_RE = re.compile(
    r"^(?P<protocol>polyv2-)?(?P<kind>highest|lowest)-temperature-"
    r"(?:(?:atomic-)?in)-(?P<city>[a-z0-9-]+)-on-"
    r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)-"
    r"(?P<day>\d{1,2})(?:-(?P<year>\d{4}))?(?:-.*)?$",
    re.IGNORECASE,
)
_MONTH_NUMBERS = {name: index + 1 for index, name in enumerate(_MONTHS)}
_MONTH_NUMBERS.update({name[:3]: index + 1 for index, name in enumerate(_MONTHS)})
_MONTH_NUMBERS["sept"] = 9
_CITY_ALIASES = {"new-york-city": "nyc"}


@dataclass(frozen=True, slots=True)
class WeatherEventRef:
    kind: WeatherKind
    city_slug: str
    date: date
    version: str = "v1"


def weather_event_slug(
    kind: WeatherKind,
    city_slug: str,
    target_date: date,
    *,
    version: str = "v1",
) -> str:
    """Build the canonical Gamma event slug for a daily temperature market."""
    if version not in {"v1", "v2"}:
        raise ValueError(f"unsupported weather event version: {version!r}")
    month = _MONTHS[target_date.month - 1]
    prefix = "polyv2-" if version == "v2" else ""
    return (
        f"{prefix}{kind}-temperature-in-{city_slug}-on-"
        f"{month}-{target_date.day}-{target_date.year}"
    )


def parse_weather_event_slug(
    slug: str | None,
    *,
    reference_date: date | None = None,
) -> WeatherEventRef | None:
    if not slug:
        return None
    match = WEATHER_EVENT_SLUG_RE.match(slug)
    if match is not None:
        month = _MONTHS.index(match.group("month").lower()) + 1
        try:
            target_date = date(int(match.group("year")), month, int(match.group("day")))
        except ValueError:
            return None
        return WeatherEventRef(
            kind=match.group("kind").lower(),  # type: ignore[arg-type]
            city_slug=match.group("city").lower(),
            date=target_date,
            version="v2" if match.group("protocol") else "v1",
        )

    # Legacy slugs are only unambiguous with an event reference date.
    if reference_date is None:
        return None
    legacy = LEGACY_WEATHER_EVENT_SLUG_RE.match(slug)
    if legacy is None:
        return None
    month = _MONTH_NUMBERS[legacy.group("month").lower()]
    day = int(legacy.group("day"))
    year = legacy.group("year")
    years = {reference_date.year}
    if year is not None:
        years.add(int(year))
    else:
        years.update({reference_date.year - 1, reference_date.year + 1})
    candidates: list[date] = []
    for candidate_year in years:
        try:
            candidates.append(date(candidate_year, month, day))
        except ValueError:
            continue
    if not candidates:
        return None
    target_date = min(
        candidates,
        key=lambda candidate: (abs((candidate - reference_date).days), candidate),
    )
    if abs((target_date - reference_date).days) > 366:
        return None
    return WeatherEventRef(
        kind=legacy.group("kind").lower(),  # type: ignore[arg-type]
        city_slug=_CITY_ALIASES.get(legacy.group("city").lower(), legacy.group("city").lower()),
        date=target_date,
        version="v2" if legacy.group("protocol") else "v1",
    )


def is_weather_event_slug(slug: str | None) -> bool:
    return parse_weather_event_slug(slug) is not None
