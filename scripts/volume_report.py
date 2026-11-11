#!/usr/bin/env python
"""Measure 30-day weather volume and liquidity for the station shortlist.

The daily market volume is noisy. This report probes the canonical event slugs
for each station/date pair and sums ``volume1mo`` from Gamma, then compares the
shortlist against the ``$10k/day`` expansion threshold.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import date, timedelta

from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.domain.slugs import parse_weather_event_slug

SHORTLIST: tuple[tuple[str, str], ...] = (
    ("los-angeles", "KLAX"),
    ("houston", "KHOU"),
    ("denver", "KDEN"),
    ("seattle", "KSEA"),
    ("miami", "KMIA"),
)
BENCHMARKS: tuple[tuple[str, str], ...] = (
    ("nyc", "KLGA"),
    ("chicago", "KORD"),
    ("atlanta", "KATL"),
    ("london", "EGLL"),
    ("hong-kong", "HKG"),
)
THRESHOLD_PER_DAY = 10_000.0


def _volume(event: GammaEvent) -> float:
    raw = event.raw.get("volume1mo") or event.raw.get("volume") or 0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()

    end = args.end or (date.today() - timedelta(days=1))
    dates = [end - timedelta(days=i) for i in range(args.days - 1, -1, -1)]
    cities = SHORTLIST + BENCHMARKS
    print(f"window={dates[0]}..{dates[-1]} days={len(dates)}")

    async with GammaClient(timeout=30) as gamma:
        events = await gamma.probe_weather_events(
            [city for city, _ in cities],
            dates,
            max_concurrency=args.concurrency,
        )

    by_city: dict[str, list[GammaEvent]] = defaultdict(list)
    for event in events:
        ref = parse_weather_event_slug(event.slug)
        if ref is not None and ref.date in dates:
            by_city[ref.city_slug].append(event)

    print(
        f"{'city':12} {'station':7} {'events':>6} {'dates':>5} "
        f"{'volume30d':>12} {'per_day':>9} {'highest':>10} {'lowest':>9} {'zero':>5} pass"
    )
    passed = 0
    for city, station in cities:
        rows = by_city.get(city, [])
        total = highest = lowest = 0.0
        covered: set[date] = set()
        zero = 0
        for event in rows:
            ref = parse_weather_event_slug(event.slug)
            if ref is None:
                continue
            volume = _volume(event)
            total += volume
            covered.add(ref.date)
            if ref.kind == "highest":
                highest += volume
            else:
                lowest += volume
            if volume == 0:
                zero += 1
        per_day = total / len(dates)
        is_shortlist = (city, station) in SHORTLIST
        passed_flag = per_day >= THRESHOLD_PER_DAY
        if is_shortlist and passed_flag:
            passed += 1
        print(
            f"{city:12} {station:7} {len(rows):6d} {len(covered):5d} "
            f"{total:12.0f} {per_day:9.0f} {highest:10.0f} {lowest:9.0f} "
            f"{zero:5d} {'YES' if passed_flag else 'NO'}"
        )

    print(f"shortlist_pass={passed}/{len(SHORTLIST)} threshold=${THRESHOLD_PER_DAY:,.0f}/day")
    return 0 if passed == len(SHORTLIST) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
