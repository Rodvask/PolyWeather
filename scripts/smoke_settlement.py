#!/usr/bin/env python
"""Validate the METAR settlement parser against one Polymarket weather event.

Example:
    python scripts/smoke_settlement.py \
        highest-temperature-in-los-angeles-on-november-8-2026 \
        --icao KLAX --timezone America/Los_Angeles --unit F --kind highest
"""

from __future__ import annotations

import argparse
import asyncio
from decimal import Decimal

from polyweather.data.gamma import GammaClient
from polyweather.data.metar import MetarClient, observations_for_date
from polyweather.domain.models import (
    SettlementSource,
    SettlementSpec,
    SettlementStatistic,
    Unit,
    Venue,
)
from polyweather.domain.settlement import settlement_value
from polyweather.domain.slugs import parse_weather_event_slug


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug", help="Gamma event slug")
    parser.add_argument("--icao", required=True, help="Station ICAO, e.g. KLAX")
    parser.add_argument("--timezone", required=True, help="IANA timezone")
    parser.add_argument("--unit", choices=["C", "F"], required=True, help="Contract unit")
    parser.add_argument("--kind", choices=["highest", "lowest"], required=True)
    parser.add_argument("--market-id", default="smoke", help="SettlementSpec.market_id")
    args = parser.parse_args()

    ref = parse_weather_event_slug(args.slug)
    if ref is None or ref.kind != args.kind:
        raise SystemExit(f"slug is not a {args.kind} weather event: {args.slug}")

    async with GammaClient() as gamma, MetarClient() as metar:
        event = await gamma.fetch_event_by_slug(args.slug)
        if event is None:
            raise SystemExit(f"event not found: {args.slug}")
        sources = {market.resolution_source for market in event.markets if market.resolution_source}
        if len(sources) != 1:
            raise SystemExit(f"expected one resolution source, got {sorted(sources)}")
        source = sources.pop()
        raw = await metar.fetch_from_url(source)

    observations = observations_for_date(
        raw,
        station_icao=args.icao,
        target_date=ref.date,
        timezone=args.timezone,
    )
    spec = SettlementSpec(
        venue=Venue.POLYMARKET_GLOBAL,
        market_id=args.market_id,
        station_id=f"polymarket:{args.icao}",
        date_local=ref.date,
        timezone=args.timezone,
        source=SettlementSource.METAR_ROUTINE,
        statistic=(
            SettlementStatistic.HIGHEST if args.kind == "highest" else SettlementStatistic.LOWEST
        ),
        unit=Unit(args.unit),
        bracket_width=Decimal("2") if args.unit == "F" else Decimal("1"),
        fallback_sources=(SettlementSource.WEATHER_UNDERGROUND,),
    )
    result = settlement_value(spec, observations)

    print(f"event={args.slug}")
    print(f"source={source}")
    print(f"raw_lines={len(raw)} observations={len(observations)}")
    print(
        f"routine={result.routine_report_count} value={result.value}{args.unit} "
        f"is_final={result.is_final}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
