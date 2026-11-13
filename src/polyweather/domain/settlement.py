"""METAR parsing and settlement evaluation.

The settlement statistic is deliberately not "the real daily maximum". For
Polymarket.com it is the maximum of *routine* METAR reports for the local
calendar day, using the T-group tenths when present and the body integer
otherwise, converted to the contract unit and rounded half-up.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from zoneinfo import ZoneInfo

from polyweather.domain.models import (
    Bracket,
    MetarObservation,
    MetarParseResult,
    ReportType,
    SettlementResult,
    SettlementSpec,
    SettlementStatistic,
    Unit,
)

_T_GROUP_RE = re.compile(r"\bT([01]\d{3})([01]\d{3})\b")
_BODY_TEMP_RE = re.compile(r"\b(M?\d{2})/(M?\d{2})\b")
_TIME_RE = re.compile(r"\b(\d{2})(\d{2})(\d{2})Z\b")
_QNH_RE = re.compile(r"\bQ(\d{3,4})\b")
_STATION_RE = re.compile(r"^[A-Z]{4}$")

_SKIP_TOKENS = {"METAR", "SPECI", "COR", "AUTO", "NIL", "AMD"}


def _temperature_from_code(code: str) -> Decimal:
    """Decode a METAR T-group temperature code (e.g. 0128 -> 12.8)."""
    if len(code) != 4:
        raise ValueError(f"invalid temperature code: {code!r}")
    sign = Decimal("-1") if code[0] == "1" else Decimal("1")
    return sign * Decimal(int(code[1:])) / Decimal(10)


def _temperature_from_body(token: str) -> Decimal:
    if token.startswith("M"):
        return -Decimal(int(token[1:]))
    return Decimal(int(token))


def _extract_station(tokens: list[str]) -> str | None:
    for token in tokens:
        if token in _SKIP_TOKENS:
            continue
        if _STATION_RE.match(token):
            return token
    return None


def parse_metar(raw: str) -> MetarParseResult:
    """Parse a raw METAR/SPECI string.

    The parser is intentionally tolerant: it extracts what the settlement rule
    needs and leaves winds, clouds, etc. to other components.
    """
    text = " ".join(raw.strip().split())
    tokens = text.split()
    upper = text.upper()

    is_speci = "SPECI" in tokens[:2] or upper.startswith("SPECI")
    is_correction = "COR" in tokens[:3] or " COR " in f" {upper} "
    report_type = ReportType.SPECI if is_speci else ReportType.ROUTINE
    if not tokens:
        report_type = ReportType.UNKNOWN

    station = _extract_station(tokens)

    day = hour = minute = None
    time_match = _TIME_RE.search(text)
    if time_match:
        day, hour, minute = (int(part) for part in time_match.groups())

    t_group = _T_GROUP_RE.search(text)
    body = _BODY_TEMP_RE.search(text)

    temp_c: Decimal | None = None
    dewpoint_c: Decimal | None = None
    if t_group:
        temp_c = _temperature_from_code(t_group.group(1))
        dewpoint_c = _temperature_from_code(t_group.group(2))
    elif body:
        temp_c = _temperature_from_body(body.group(1))
        dewpoint_c = _temperature_from_body(body.group(2))

    qnh_match = _QNH_RE.search(text)
    qnh = Decimal(int(qnh_match.group(1))) if qnh_match else None

    return MetarParseResult(
        raw=raw,
        station_icao=station,
        report_type=report_type,
        is_correction=is_correction,
        day=day,
        hour=hour,
        minute=minute,
        temp_c=temp_c,
        dewpoint_c=dewpoint_c,
        qnh_hpa=qnh,
    )


def metar_utc_datetime(
    parsed: MetarParseResult,
    local_date: date,
    timezone: str,
) -> datetime | None:
    """Resolve a METAR day/time to UTC for the given local calendar date.

    METAR reports carry only day-of-month, not month/year. We try the previous,
    current and next month and keep the candidate whose local date matches.
    """
    if parsed.day is None or parsed.hour is None or parsed.minute is None:
        return None

    tz = ZoneInfo(timezone)
    candidates: list[datetime] = []
    for month_offset in (-1, 0, 1):
        year = local_date.year
        month = local_date.month + month_offset
        while month < 1:
            month += 12
            year -= 1
        while month > 12:
            month -= 12
            year += 1
        try:
            candidate = datetime(
                year,
                month,
                parsed.day,
                parsed.hour,
                parsed.minute,
                tzinfo=UTC,
            )
        except ValueError:
            continue
        if candidate.astimezone(tz).date() == local_date:
            candidates.append(candidate)

    if not candidates:
        return None
    return min(candidates)


def to_observation(
    parsed: MetarParseResult,
    *,
    observed_at_utc: datetime | None = None,
    source: str = "unknown",
    revision: int = 0,
) -> MetarObservation:
    return MetarObservation(
        raw=parsed.raw,
        station_icao=parsed.station_icao,
        report_type=parsed.report_type,
        observed_at_utc=observed_at_utc,
        temp_c=parsed.temp_c,
        dewpoint_c=parsed.dewpoint_c,
        is_correction=parsed.is_correction,
        source=source,
        revision=revision,
    )


def convert_c_to_f(value_c: Decimal) -> Decimal:
    return value_c * Decimal(9) / Decimal(5) + Decimal(32)


def temperature_for_unit(value_c: Decimal, unit: Unit) -> Decimal:
    return convert_c_to_f(value_c) if unit is Unit.F else value_c


def convert_temperature(value: Decimal, from_unit: Unit, to_unit: Unit) -> Decimal:
    """Convert a temperature between C and F without rounding.

    Settlement labels can be reported in a different unit than the market
    ladder. Conversion is exact; the bracket test remains half-open on the
    market's own unit boundaries.
    """
    if from_unit is to_unit:
        return value
    if from_unit is Unit.C and to_unit is Unit.F:
        return convert_c_to_f(value)
    if from_unit is Unit.F and to_unit is Unit.C:
        return (value - Decimal(32)) * Decimal(5) / Decimal(9)
    raise ValueError(f"unsupported temperature conversion: {from_unit!r} -> {to_unit!r}")


def round_half_up(value: Decimal) -> Decimal:
    """Round to the nearest integer, with .5 going toward +infinity.

    Decimal's ROUND_HALF_UP rounds away from zero, so -8.5 would become -9.
    The settlement rules use half-up (toward +infinity), so -8.5 -> -8.
    """
    return (value + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR)


def settlement_value(
    spec: SettlementSpec,
    observations: Iterable[MetarObservation],
    brackets: Iterable[Bracket] = (),
    *,
    is_final: bool = False,
) -> SettlementResult:
    """Compute the official settlement value from a day's observations.

    ``observations`` must already be limited to the local settlement day.
    SPECI reports are excluded. If ``brackets`` is provided, the result includes
    the matching bracket label.
    """
    all_reports = list(observations)
    routine = [obs for obs in all_reports if obs.report_type is not ReportType.SPECI]
    values = [
        temperature_for_unit(obs.temp_c, spec.unit) for obs in routine if obs.temp_c is not None
    ]
    if not values:
        raise ValueError(f"no routine METAR temperatures for {spec.market_id}")

    raw_value = max(values) if spec.statistic is SettlementStatistic.HIGHEST else min(values)
    rounded = round_half_up(raw_value)

    # Imported lazily to keep settlement parsing independent of bracket parsing.
    from polyweather.domain.brackets import assign_bracket

    bracket_label = assign_bracket(rounded, brackets).label if brackets else ""

    return SettlementResult(
        market_id=spec.market_id,
        value=rounded,
        unit=spec.unit,
        bracket=bracket_label,
        report_count=len(all_reports),
        routine_report_count=len(routine),
        parser_version=spec.parser_version,
        is_final=is_final,
    )


def day_bounds_utc(local_date: date, timezone: str) -> tuple[datetime, datetime]:
    """Return [start, end) UTC bounds for a local calendar day."""
    tz = ZoneInfo(timezone)
    start_local = datetime.combine(local_date, datetime.min.time(), tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)
