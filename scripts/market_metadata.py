#!/usr/bin/env python
"""Audit current/future weather market metadata from Gamma.

Checks the gate invariants for both CTF v1 and Protocol v2: min order size,
tick set, neg-risk, fee flags, and `acceptingOrders`. V2 markets must also
expose binary position IDs and a fee schedule.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal

from polyweather.data.gamma import GammaClient
from polyweather.domain.slugs import parse_weather_event_slug

EXPECTED_MIN_SIZE = Decimal("5")
EXPECTED_TICKS = {Decimal("0.001"), Decimal("0.01")}


def _values(counts: Counter[str], prefix: str) -> dict[str, int]:
    return {
        key.split(":", 1)[1]: value for key, value in counts.items() if key.startswith(f"{prefix}:")
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-active", action="store_true", help="include past active events")
    args = parser.parse_args()

    today = datetime.now(UTC).date()
    async with GammaClient(timeout=30) as gamma:
        events = await gamma.fetch_weather_events(limit=100, max_pages=30)
    if not args.all_active:
        events = tuple(
            event
            for event in events
            if (ref := parse_weather_event_slug(event.slug)) is not None and ref.date >= today
        )

    counts: Counter[str] = Counter()
    anomalies: list[str] = []
    for event in events:
        counts["events"] += 1
        for market in event.markets:
            counts["markets"] += 1
            counts[f"version:{market.version}"] += 1
            counts[f"tick:{market.tick_size}"] += 1
            counts[f"min:{market.min_order_size}"] += 1
            counts[f"accepting:{market.accepting_orders}"] += 1
            counts[f"neg_risk:{market.neg_risk}"] += 1
            counts[f"fees_enabled:{market.raw.get('feesEnabled')}"] += 1
            counts[f"maker_base_fee:{market.raw.get('makerBaseFee')}"] += 1
            counts[f"taker_base_fee:{market.raw.get('takerBaseFee')}"] += 1
            counts[f"position_ids:{len(market.position_ids)}"] += 1
            counts[f"fee_schedule:{bool(market.fee_schedule)}"] += 1

            label = f"{event.slug}:{market.slug}"
            if market.version not in {"v1", "v2"}:
                anomalies.append(f"{label} version={market.version}")
            if market.version == "v2" and len(market.position_ids) < 2:
                anomalies.append(f"{label} missing positionIds")
            if market.version == "v2" and not market.fee_schedule:
                anomalies.append(f"{label} missing feeSchedule")
            if market.min_order_size != EXPECTED_MIN_SIZE:
                anomalies.append(f"{label} min_order_size={market.min_order_size}")
            if market.tick_size not in EXPECTED_TICKS:
                anomalies.append(f"{label} tick_size={market.tick_size}")
            if not market.neg_risk:
                anomalies.append(f"{label} neg_risk={market.neg_risk}")
            if market.raw.get("feesEnabled") is not True:
                anomalies.append(f"{label} feesEnabled={market.raw.get('feesEnabled')}")
            if market.raw.get("makerBaseFee") != 1000:
                anomalies.append(f"{label} makerBaseFee={market.raw.get('makerBaseFee')}")
            if market.raw.get("takerBaseFee") != 1000:
                anomalies.append(f"{label} takerBaseFee={market.raw.get('takerBaseFee')}")
            if not market.accepting_orders:
                anomalies.append(f"{label} acceptingOrders=false")

    print(f"events={counts['events']} markets={counts['markets']}")
    for key in (
        "version",
        "tick",
        "min",
        "accepting",
        "neg_risk",
        "fees_enabled",
        "position_ids",
        "fee_schedule",
    ):
        print(f"{key}={_values(counts, key)}")
    print(
        f"base_fees=maker={_values(counts, 'maker_base_fee')} "
        f"taker={_values(counts, 'taker_base_fee')}"
    )
    print(f"anomalies={len(anomalies)}")
    for anomaly in anomalies[:20]:
        print(f"  {anomaly}")
    return 1 if anomalies else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
