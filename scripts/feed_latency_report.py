#!/usr/bin/env python
"""Do high-frequency feeds report before the METAR and before the market?

Reads ``feed_observations`` (written by ``scripts/probe_feeds.py``) and, for
the market side, Gamma (bracket tokens) and ``quote_ticks``. ``quote_ticks`` keeps
8 days, so run the report within a week of the days it covers.

Sections per station:

* Arrival: minutes from observation to first sight, per source.
* Same sensor: feed and METAR readings at the same minute, their difference and
  how much earlier the feed reading arrived.
* New highs: every routine METAR that raised the day's high (08:00-20:00
  local). ``feed`` is when a feed reading since the previous routine report
  first showed the new value, ``metar`` when the METAR arrived, ``market`` when
  the YES mid of the new value's bracket had made half of its move, and
  ``done@feed`` how much of that move the market had made when the feed showed
  it. A feed is worth building on only if it often shows the value with most of
  the move still ahead. ``no@feed`` is what NO on the old high's bracket cost
  (one minus its best YES bid) when the feed showed the new value: buying it
  then pays ``1 - no@feed`` per share if the METAR confirms the new high.

Example:
    .venv/bin/python scripts/feed_latency_report.py --days 7
"""

from __future__ import annotations

import argparse
import bisect
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import psycopg

from polyweather.data.feeds import FEEDS
from polyweather.data.gamma import parse_gamma_event
from polyweather.domain.brackets import bracket_contains, parse_bracket_label
from polyweather.domain.settlement import round_half_up, temperature_for_unit
from polyweather.domain.slugs import weather_event_slug
from polyweather.domain.stations import StationSpec, trading_stations
from polyweather.storage import default_dsn

MAX_SPREAD = 0.15
MIN_MOVE = 0.10
FIRST_MINUTE, LAST_MINUTE = 8 * 60, 20 * 60


@dataclass(frozen=True, slots=True)
class Reading:
    source: str
    observed_at: datetime
    temp_c: float
    first_seen_at: datetime | None
    report_type: str | None


@dataclass(frozen=True, slots=True)
class NewHigh:
    at: datetime
    previous: int
    value: int
    feed_seen: datetime | None
    metar_seen: datetime | None


def settle(temp_c: float, station: StationSpec) -> int:
    return int(round_half_up(temperature_for_unit(Decimal(str(temp_c)), station.unit)))


def summary(values: Sequence[float]) -> str:
    if not values:
        return "n=0"
    ordered = sorted(values)
    p90 = ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))]
    return f"n={len(ordered)} median={statistics.median(ordered):.1f} p90={p90:.1f}"


def minutes(later: datetime | None, earlier: datetime | None) -> float | None:
    if later is None or earlier is None:
        return None
    return (later - earlier).total_seconds() / 60.0


def new_highs(readings: Sequence[Reading], station: StationSpec) -> list[NewHigh]:
    """Routine METARs that raised the local day's high, with when feeds showed it."""
    tz = ZoneInfo(station.timezone)
    routine = sorted(
        (r for r in readings if r.source == "metar" and r.report_type == "METAR"),
        key=lambda r: r.observed_at,
    )
    feeds = [r for r in readings if r.source != "metar" and r.first_seen_at is not None]
    out: list[NewHigh] = []
    high: dict[object, int] = {}
    previous_at: datetime | None = None
    for report in routine:
        local = report.observed_at.astimezone(tz)
        value = settle(report.temp_c, station)
        day_high = high.get(local.date())
        minute = local.hour * 60 + local.minute
        if day_high is not None and value > day_high and FIRST_MINUTE <= minute <= LAST_MINUTE:
            since = previous_at or report.observed_at - timedelta(hours=1)
            shown = [
                r.first_seen_at
                for r in feeds
                if since < r.observed_at <= report.observed_at
                and settle(r.temp_c, station) >= value
            ]
            out.append(
                NewHigh(report.observed_at, day_high, value, min(shown, default=None),
                        report.first_seen_at)
            )
        high[local.date()] = max(value, day_high) if day_high is not None else value
        previous_at = report.observed_at
    return out


def mid_at(times: Sequence[datetime], mids: Sequence[float], at: datetime) -> float | None:
    index = bisect.bisect_right(times, at) - 1
    return mids[index] if index >= 0 else None


def half_move(
    times: Sequence[datetime], mids: Sequence[float], start: datetime, before: float, after: float
) -> datetime | None:
    """First quote from ``start`` on past the midpoint between ``before`` and ``after``."""
    half = (before + after) / 2
    rising = after > before
    first = bisect.bisect_left(times, start)
    for at, mid in zip(times[first:], mids[first:], strict=True):
        if (mid >= half) if rising else (mid <= half):
            return at
    return None


GAMMA_EVENTS = "https://gamma-api.polymarket.com/events"
_LADDERS: dict[str, list[tuple[str, str]]] = {}


def ladder_tokens(slug: str) -> list[tuple[str, str]]:
    """``(label, YES token)`` of every bracket of an event, from Gamma.

    ``market_snapshots`` stopped being written when the engine replaced the
    research pipeline, so the tokens come from Gamma, which keeps closed events.
    """
    if slug not in _LADDERS:
        response = httpx.get(GAMMA_EVENTS, params={"slug": slug}, timeout=20.0)
        response.raise_for_status()
        markets = [
            market
            for item in response.json()
            if isinstance(item, dict)
            for market in parse_gamma_event(item).markets
        ]
        _LADDERS[slug] = [
            (market.group_item_title, market.yes_token)
            for market in markets
            if market.group_item_title and market.yes_token
        ]
    return _LADDERS[slug]


def _token(station: StationSpec, event: NewHigh, value: int) -> str | None:
    local_day = event.at.astimezone(ZoneInfo(station.timezone)).date()
    slug = weather_event_slug("highest", station.slug_city, local_day)
    for label, yes in ladder_tokens(slug):
        try:
            bracket = parse_bracket_label(label, station.unit)
        except ValueError:
            continue
        if bracket_contains(bracket, Decimal(value)):
            return yes
    return None


def _quotes(
    conn: psycopg.Connection, token: str, event: NewHigh
) -> list[tuple[datetime, float | None, float | None]]:
    rows = conn.execute(
        """
        SELECT received_at, bid_price, ask_price FROM quote_ticks
        WHERE token_id = %s AND received_at BETWEEN %s AND %s ORDER BY received_at
        """,
        (token, event.at - timedelta(hours=2), event.at + timedelta(hours=1)),
    ).fetchall()
    return [
        (at, None if bid is None else float(bid), None if ask is None else float(ask))
        for at, bid, ask in rows
    ]


def _yes_quotes(
    conn: psycopg.Connection, station: StationSpec, event: NewHigh
) -> tuple[list[datetime], list[float]] | None:
    token = _token(station, event, event.value)
    if token is None:
        return None
    times, mids = [], []
    for at, bid, ask in _quotes(conn, token, event):
        if bid is not None and ask is not None and ask - bid <= MAX_SPREAD:
            times.append(at)
            mids.append((bid + ask) / 2)
    return (times, mids) if times else None


def no_ask_at(
    conn: psycopg.Connection, station: StationSpec, event: NewHigh, at: datetime
) -> float | None:
    """Price of NO on the old high's bracket at ``at``: one minus its best YES bid."""
    token = _token(station, event, event.previous)
    if token is None:
        return None
    quotes = [q for q in _quotes(conn, token, event) if q[0] <= at]
    if not quotes or quotes[-1][1] is None:
        return None
    return 1.0 - quotes[-1][1]


def report(conn: psycopg.Connection, since: datetime, until: datetime) -> None:
    stations = {spec.icao: spec for spec in trading_stations()}
    for icao in sorted({feed.icao for feed in FEEDS}):
        station = stations[icao]
        readings = [
            Reading(*row)
            for row in conn.execute(
                """
                SELECT source, observed_at, temp_c, first_seen_at, report_type
                FROM feed_observations
                WHERE station_icao = %s AND observed_at >= %s AND observed_at < %s
                ORDER BY observed_at
                """,
                (icao, since, until),
            )
        ]
        print(f"\n## {icao} {station.city}")
        print("Arrival (minutes after observation):")
        for source in sorted({r.source for r in readings}):
            delays = [
                minutes(r.first_seen_at, r.observed_at)
                for r in readings
                if r.source == source and r.first_seen_at is not None
                and (source != "metar" or r.report_type == "METAR")
            ]
            print(f"  {source:6} {summary([d for d in delays if d is not None])}")

        metar = {r.observed_at: r for r in readings if r.source == "metar"}
        pairs = [(r, metar[r.observed_at]) for r in readings
                 if r.source != "metar" and r.observed_at in metar]
        if pairs:
            diffs = [abs(f.temp_c - m.temp_c) for f, m in pairs]
            same = sum(settle(f.temp_c, station) == settle(m.temp_c, station) for f, m in pairs)
            leads = [minutes(m.first_seen_at, f.first_seen_at) for f, m in pairs]
            leads = [lead for lead in leads if lead is not None]
            print(f"Same sensor: {len(pairs)} pairs, mean |diff| {statistics.fmean(diffs):.2f} C, "
                  f"same settlement value {same}/{len(pairs)}")
            print(f"  feed earlier than the METAR by (minutes): {summary(leads)}")

        print("New highs (minutes after observation):")
        print("  local  high   feed  metar  market  done@feed  no@feed")
        for event in new_highs(readings, station):
            feed = minutes(event.feed_seen, event.at)
            metar_seen = minutes(event.metar_seen, event.at)
            market = done = None
            quotes = _yes_quotes(conn, station, event)
            if quotes is not None:
                times, mids = quotes
                before = mid_at(times, mids, event.at - timedelta(minutes=30))
                after = mid_at(times, mids, event.at + timedelta(minutes=30))
                if before is not None and after is not None and abs(after - before) >= MIN_MOVE:
                    start = event.at - timedelta(minutes=30)
                    crossed = half_move(times, mids, start, before, after)
                    market = minutes(crossed, event.at)
                    if event.feed_seen is not None:
                        now = mid_at(times, mids, event.feed_seen)
                        done = None if now is None else (now - before) / (after - before)

            def fmt(value: float | None) -> str:
                return "  -  " if value is None else f"{value:+5.1f}"

            no_ask = (
                None if event.feed_seen is None
                else no_ask_at(conn, station, event, event.feed_seen)
            )
            local = event.at.astimezone(ZoneInfo(station.timezone)).strftime("%m-%d %H:%M")
            print(f"  {local} {event.previous:>3}->{event.value:<3} {fmt(feed)} {fmt(metar_seen)} "
                  f"{fmt(market)}  {'  -' if done is None else f'{done:4.0%}'}"
                  f"     {'  -' if no_ask is None else f'{no_ask:.3f}'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=default_dsn())
    parser.add_argument("--days", type=float, default=7.0)
    args = parser.parse_args()
    until = datetime.now(UTC)
    with psycopg.connect(args.dsn, autocommit=True) as conn:
        report(conn, until - timedelta(days=args.days), until)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
