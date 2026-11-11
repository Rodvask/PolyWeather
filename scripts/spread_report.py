#!/usr/bin/env python
"""Report current top-of-book spread and depth for the US shortlist.

This is a one-shot snapshot, not a multi-day liquidity study. It selects the
nearest current/future ``highest`` event per city, falling back to the next
event when the CLOB book is already empty, and reads every bracket from the
public CLOB order book.
"""

from __future__ import annotations

import asyncio
import statistics
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from polyweather.data.clob import ClobClient
from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.domain.stations import initial_stations

SHORTLIST: tuple[tuple[str, str], ...] = (
    ("los-angeles", "KLAX"),
    ("houston", "KHOU"),
    ("denver", "KDEN"),
    ("seattle", "KSEA"),
    ("miami", "KMIA"),
)
MAX_SPREAD_CENTS = Decimal("5")


def _local_dates(now: datetime) -> dict[str, date]:
    timezone_by_icao = {station.icao: station.timezone for station in initial_stations()}
    return {
        city: now.astimezone(ZoneInfo(timezone_by_icao[station])).date()
        for city, station in SHORTLIST
    }


def _candidate_events(
    events: tuple[GammaEvent, ...],
    local_dates: dict[str, date],
) -> dict[str, list[GammaEvent]]:
    candidates: dict[str, list[GammaEvent]] = defaultdict(list)
    for event in events:
        ref = parse_weather_event_slug(event.slug)
        local_date = local_dates.get(ref.city_slug if ref is not None else "")
        if ref is None or local_date is None or ref.kind != "highest":
            continue
        if ref.date < local_date:
            continue
        candidates[ref.city_slug].append(event)
    return {
        city: sorted(rows, key=lambda event: parse_weather_event_slug(event.slug).date)
        for city, rows in candidates.items()
    }


async def _book_stats(
    clob: ClobClient, event: GammaEvent
) -> tuple[int, list[Decimal], list[Decimal]]:
    semaphore = asyncio.Semaphore(4)

    async def one(market):
        if not market.clob_token_ids:
            return None
        async with semaphore:
            try:
                token_id = market.yes_token
                if token_id is None:
                    return None
                return await clob.get_book(token_id)
            except Exception:
                return None

    books = await asyncio.gather(*(one(market) for market in event.markets))
    spreads: list[Decimal] = []
    depths: list[Decimal] = []
    for book in books:
        if book is None or book.best_bid is None or book.best_ask is None:
            continue
        spread = book.best_ask.price - book.best_bid.price
        if spread <= 0:
            continue
        spreads.append(spread * 100)
        depths.append(book.best_bid.size + book.best_ask.size)
    return len(spreads), spreads, depths


def _p90(values: list[Decimal]) -> Decimal:
    if not values:
        return Decimal(0)
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(len(ordered) * 0.9))
    return ordered[index]


async def main() -> int:
    local_dates = _local_dates(datetime.now(UTC))
    async with GammaClient(timeout=30) as gamma:
        events = await gamma.fetch_weather_events(limit=100, max_pages=30)
    candidates = _candidate_events(events, local_dates)
    failures = 0
    print("city         event date       brackets  spread_med_c  spread_p90_c  depth_med  pass")
    async with ClobClient() as clob:
        for city, station in SHORTLIST:
            city_events = candidates.get(city, [])
            if not city_events:
                print(f"{city:12} {station:7} missing")
                failures += 1
                continue
            chosen: tuple[GammaEvent, int, list[Decimal], list[Decimal]] | None = None
            fallback: tuple[GammaEvent, int, list[Decimal], list[Decimal]] | None = None
            for candidate in city_events:
                count, spreads, depths = await _book_stats(clob, candidate)
                result = (candidate, count, spreads, depths)
                if fallback is None or count > fallback[1]:
                    fallback = result
                # A live event should have books for most brackets; otherwise
                # Gamma can still report accepting_orders while the CLOB is empty.
                if count and count >= max(1, len(candidate.markets) // 2):
                    chosen = result
                    break
            if chosen is None:
                chosen = fallback or (city_events[0], 0, [], [])
            event, count, spreads, depths = chosen
            ref = parse_weather_event_slug(event.slug)
            median_spread = statistics.median(spreads) if spreads else Decimal(0)
            median_depth = statistics.median(depths) if depths else Decimal(0)
            passed = median_spread <= MAX_SPREAD_CENTS and count > 0
            if not passed:
                failures += 1
            print(
                f"{city:12} {station:7} {ref.date} {count:8d} "
                f"{median_spread:13.2f} {_p90(spreads):13.2f} "
                f"{median_depth:10.1f} {'YES' if passed else 'NO'}"
            )
    print(f"snapshot_pass={len(SHORTLIST) - failures}/{len(SHORTLIST)}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
