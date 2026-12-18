"""Empirical model of the rest of the day's maximum temperature.

The daily high settles on the routine METARs of one local day. Once part of the
day is observed, the settlement value is ``max_so_far + rise`` where ``rise``
is how much the high still climbs. This module estimates the distribution of
``rise`` from the station's own history: the same station, days within a
seasonal window of the target date, the same local clock minute and the same
gap between the running maximum and the latest temperature.

Only days strictly before the target date are analogs, so the estimate is
point-in-time. Values are the settlement values: routine reports only, the
T-group temperature when present, converted to the ladder unit and rounded
half-up, exactly as :func:`polyweather.domain.settlement.settlement_value`.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.models import Bracket, Unit
from polyweather.domain.settlement import parse_metar, round_half_up, temperature_for_unit

ROUTINE_TYPES = frozenset({"METAR", "ROUTINE"})
# A full analog day needs reports late enough to contain the final high and
# enough reports overall that a missing hour cannot hide it.
MIN_DAY_REPORTS = 20
LAST_REPORT_MINUTE = 22 * 60
MIN_SCHEDULE_REPEATS = 6
DEFAULT_CADENCE = 30
# A day is "anchored" when the high is unlikely to climb this much further;
# before that the outcome depends on today's weather, which the model ignores.
OPEN_RISE = {Unit.F: 3, Unit.C: 2}


@dataclass(frozen=True, slots=True)
class ObservationRow:
    observed_at_utc: datetime
    report_type: str
    raw: str
    temp_c: Decimal | None


@dataclass(frozen=True, slots=True)
class DayTrace:
    """Settlement-unit values of one local day, in observation order."""

    day: date
    minutes: tuple[int, ...]
    values: tuple[int, ...]
    last_obs_at: datetime | None = None

    @property
    def complete(self) -> bool:
        return len(self.values) >= MIN_DAY_REPORTS and self.minutes[-1] >= LAST_REPORT_MINUTE

    def state_before(self, minute: int) -> tuple[int, int] | None:
        """Return ``(max_so_far, latest)`` over reports before ``minute``."""
        seen = [value for at, value in zip(self.minutes, self.values, strict=True) if at < minute]
        if not seen:
            return None
        return max(seen), seen[-1]

    def cadence(self) -> int:
        """Typical minutes between the day's recent routine reports.

        The median of the last few gaps, so one missing report does not double
        it; with a single report the shortest common schedule (30) is assumed.
        """
        tail = self.minutes[-7:]
        gaps = sorted(later - earlier for earlier, later in zip(tail, tail[1:], strict=False))
        if not gaps:
            return DEFAULT_CADENCE
        return gaps[(len(gaps) - 1) // 2]


def settlement_unit_value(row: ObservationRow, unit: Unit, *, routine: bool) -> int | None:
    """Return the rounded settlement value of one routine report, else ``None``."""
    if not routine:
        return None
    temp_c = parse_metar(row.raw).temp_c
    if temp_c is None:
        temp_c = row.temp_c
    if temp_c is None:
        return None
    return int(round_half_up(temperature_for_unit(Decimal(temp_c), unit)))


def scheduled_reports(rows: Iterable[ObservationRow]) -> frozenset[tuple[date, int]]:
    """``(UTC date, minute past the hour)`` pairs on the station's schedule.

    Many stations issue routine METARs every 30 minutes (for example :20 and
    :50 at EGLC). The IEM archive labels the second of each pair "speci", but
    they are routine reports and count for settlement. Schedules change over
    time (ZUUU went from hourly to half-hourly in late 2026), so the schedule
    is inferred per day: a minute is on schedule when it repeats at least
    ``MIN_SCHEDULE_REPEATS`` times that day and at least half as often as the
    day's busiest minute. Genuine SPECIs are scattered across the hour.
    """
    counts: dict[date, Counter[int]] = {}
    for row in rows:
        at = row.observed_at_utc.astimezone(UTC)
        counts.setdefault(at.date(), Counter())[at.minute] += 1
    scheduled: set[tuple[date, int]] = set()
    for day, minutes in counts.items():
        busiest = max(minutes.values())
        for minute, count in minutes.items():
            if count >= MIN_SCHEDULE_REPEATS and count * 2 >= busiest:
                scheduled.add((day, minute))
    return frozenset(scheduled)


def build_traces(rows: Iterable[ObservationRow], timezone: str, unit: Unit) -> dict[date, DayTrace]:
    """Group routine reports into local days.

    A report is routine when its source says so or when it falls on the
    station's reporting schedule (see :func:`scheduled_reports`). Reports from
    several sources can describe the same observation; one value per
    observation timestamp is kept (they are equal after rounding).
    """
    rows = list(rows)
    schedule = scheduled_reports(rows)
    tz = ZoneInfo(timezone)
    by_day: dict[date, dict[int, tuple[int, datetime]]] = {}
    for row in rows:
        at = row.observed_at_utc.astimezone(UTC)
        routine = (
            row.report_type.upper() in ROUTINE_TYPES or (at.date(), at.minute) in schedule
        )
        value = settlement_unit_value(row, unit, routine=routine)
        if value is None:
            continue
        local = at.astimezone(tz)
        minute = local.hour * 60 + local.minute
        by_day.setdefault(local.date(), {})[minute] = (value, at)
    traces: dict[date, DayTrace] = {}
    for day, points in by_day.items():
        minutes = tuple(sorted(points))
        traces[day] = DayTrace(
            day=day,
            minutes=minutes,
            values=tuple(points[m][0] for m in minutes),
            last_obs_at=points[minutes[-1]][1] if minutes else None,
        )
    return traces


def _gap_bucket(gap: int, unit: Unit) -> int:
    """Coarse bucket of ``max_so_far - latest``: 0 while still at the high."""
    edges = (0, 2, 5) if unit is Unit.F else (0, 1, 3)
    for index, edge in enumerate(edges):
        if gap <= edge:
            return index
    return len(edges)


def _day_distance(a: date, b: date) -> int:
    diff = abs(a.timetuple().tm_yday - b.timetuple().tm_yday)
    return min(diff, 366 - diff)


@dataclass(frozen=True, slots=True)
class RiseEstimate:
    """Empirical distribution of the remaining rise over ``n`` analog days."""

    n: int
    counts: Mapping[int, int]
    conditioned_on_gap: bool

    def probability(self, max_so_far: int, bracket: Bracket) -> tuple[float, int]:
        """Return ``(p, hits)`` for the final value falling in ``bracket``."""
        hits = sum(
            count
            for rise, count in self.counts.items()
            if bracket_contains(bracket, Decimal(max_so_far + rise))
        )
        return hits / self.n, hits

    def open_tail(self, unit: Unit) -> float:
        """Share of analogs whose high still rose by ``OPEN_RISE`` or more."""
        threshold = OPEN_RISE[unit]
        return sum(count for rise, count in self.counts.items() if rise >= threshold) / self.n

    def quantile(self, q: float) -> int:
        """Smallest rise whose share of analogs at or below it reaches ``q``."""
        if not 0.0 <= q <= 1.0:
            raise ValueError("q must be within [0, 1]")
        cumulative = 0
        rises = sorted(self.counts)
        for rise in rises:
            cumulative += self.counts[rise]
            if cumulative >= q * self.n - 1e-9:
                return rise
        return rises[-1]


def estimate_rise(
    traces: Mapping[date, DayTrace],
    *,
    target: date,
    minute: int,
    max_so_far: int,
    latest: int,
    unit: Unit,
    window_days: int = 30,
    min_analogs: int = 60,
) -> RiseEstimate | None:
    """Estimate the remaining rise from complete analog days before ``target``.

    The gap condition is dropped when it leaves fewer than ``min_analogs``
    days; ``None`` means the station history is too short to price at all.
    """
    bucket = _gap_bucket(max_so_far - latest, unit)
    all_rises: Counter[int] = Counter()
    same_gap: Counter[int] = Counter()
    for day, trace in traces.items():
        if day >= target or _day_distance(day, target) > window_days or not trace.complete:
            continue
        state = trace.state_before(minute)
        if state is None:
            continue
        running, last = state
        rise = max(trace.values) - running
        all_rises[rise] += 1
        if _gap_bucket(running - last, unit) == bucket:
            same_gap[rise] += 1
    if same_gap.total() >= min_analogs:
        return RiseEstimate(n=same_gap.total(), counts=same_gap, conditioned_on_gap=True)
    if all_rises.total() >= min_analogs:
        return RiseEstimate(n=all_rises.total(), counts=all_rises, conditioned_on_gap=False)
    return None


def wilson_bounds(hits: int, n: int, z: float = 1.2816) -> tuple[float, float]:
    """One-sided Wilson interval; the default ``z`` is a 90% bound per side."""
    if n <= 0:
        raise ValueError("n must be positive")
    p = hits / n
    denominator = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True, slots=True)
class BracketProbability:
    p: float
    p_lcb: float
    p_ucb: float


def bracket_probabilities(
    estimate: RiseEstimate,
    max_so_far: int,
    brackets: Iterable[Bracket],
) -> list[BracketProbability]:
    out: list[BracketProbability] = []
    for bracket in brackets:
        p, hits = estimate.probability(max_so_far, bracket)
        low, high = wilson_bounds(hits, estimate.n)
        out.append(BracketProbability(p=p, p_lcb=low, p_ucb=high))
    return out
