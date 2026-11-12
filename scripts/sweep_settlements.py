#!/usr/bin/env python
"""Reproduce the recent-resolution settlement sweep used by Gate G0.

Compares the METAR settlement parser with the YES winner of resolved UMA
weather events. It is read-only and uses the shortlist US stations.

Example:
    python scripts/sweep_settlements.py --days 8
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
from collections import Counter
from decimal import Decimal

import httpx

from polyweather.data.gamma import GammaClient
from polyweather.data.metar import MetarClient, observations_for_date
from polyweather.domain.brackets import bracket_contains, parse_bracket_label
from polyweather.domain.catalog import resolution_icao
from polyweather.domain.models import (
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
    Venue,
)
from polyweather.domain.settlement import settlement_value
from polyweather.domain.slugs import weather_event_slug

CITIES = (
    ("KLAX", "los-angeles", "America/Los_Angeles"),
    ("KHOU", "houston", "America/Chicago"),
    ("KDEN", "denver", "America/Denver"),
    ("KSEA", "seattle", "America/Los_Angeles"),
    ("KMIA", "miami", "America/New_York"),
)
KINDS = (("highest", SettlementStatistic.HIGHEST), ("lowest", SettlementStatistic.LOWEST))


async def _fetch_with_retry(metar: MetarClient, url: str) -> tuple[str, ...]:
    delays = (1.0, 2.0, 4.0)
    for attempt in range(len(delays) + 1):
        try:
            return await metar.fetch_from_url(url)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429 or attempt == len(delays):
                raise
            await asyncio.sleep(delays[attempt])
    raise AssertionError("unreachable")


def _winner(event):
    for market in event.markets:
        if market.outcome_prices and float(market.outcome_prices[0]) > 0.99:
            return market
    return None


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=8, help="number of past days")
    parser.add_argument(
        "--end",
        type=dt.date.fromisoformat,
        default=dt.date.today() - dt.timedelta(days=1),
        help="last local date (YYYY-MM-DD); default yesterday",
    )
    parser.add_argument("--delay", type=float, default=0.25, help="seconds between events")
    args = parser.parse_args()

    checked = 0
    mismatches: list[tuple[str, str, str]] = []
    skipped: Counter[str] = Counter()

    async with GammaClient() as gamma, MetarClient() as metar:
        for icao, city, timezone in CITIES:
            for offset in range(args.days):
                target = args.end - dt.timedelta(days=offset)
                for kind, statistic in KINDS:
                    for version in ("v1", "v2"):
                        slug = weather_event_slug(kind, city, target, version=version)
                        event = await gamma.fetch_event_by_slug(slug)
                        if event is None:
                            skipped["no_event"] += 1
                            continue
                        market = _winner(event)
                        if market is None:
                            skipped["no_winner"] += 1
                            continue
                        # V1 reports UMA status; V2 reports ``resolutionStatus``
                        # (inactive/active/resolved). Accept either without
                        # treating a V2 market as unresolved forever.
                        resolution = str(
                            market.raw.get("umaResolutionStatus")
                            or market.resolution_status
                            or ""
                        ).lower()
                        if not event.closed and resolution != "resolved":
                            skipped["not_resolved"] += 1
                            continue
                        if not market.resolution_source:
                            skipped["no_source"] += 1
                            continue
                        market_station = resolution_icao(market.resolution_source) or icao
                        if market_station != icao:
                            skipped["station_mismatch"] += 1
                        try:
                            raw = await _fetch_with_retry(metar, market.resolution_source)
                            observations = observations_for_date(
                                raw,
                                station_icao=market_station,
                                target_date=target,
                                timezone=timezone,
                            )
                            spec = SettlementSpec(
                                venue=Venue.POLYMARKET_GLOBAL,
                                market_id=market.market_id,
                                station_id=f"polymarket_global:{market_station}",
                                date_local=target,
                                timezone=timezone,
                                source=SettlementSource.METAR_ROUTINE,
                                statistic=statistic,
                                unit=Unit.F,
                                bracket_width=Decimal("2"),
                                fallback_sources=(SettlementSource.WEATHER_UNDERGROUND,),
                            )
                            result = settlement_value(spec, observations, is_final=True)
                            label = market.group_item_title or market.question
                            bracket = parse_bracket_label(label, default_unit=Unit.F)
                        except Exception as exc:
                            skipped[f"error:{type(exc).__name__}"] += 1
                            print(f"SKIP {slug}: {type(exc).__name__}: {exc}")
                            continue

                        checked += 1
                        ok = bracket_contains(bracket, result.value)
                        if not ok:
                            mismatches.append((slug, label, str(result.value)))
                            print(f"MISMATCH {slug}: value={result.value} winner={label}")
                        else:
                            print(f"OK {slug}: value={result.value} winner={label}")
                        await asyncio.sleep(args.delay)

    print(f"SUMMARY checked={checked} mismatches={len(mismatches)} skipped={dict(skipped)}")
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
