"""Phase 0 smoke test: discover weather markets and read a live book.

Read-only. No credentials.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

from polyweather.data.clob import ClobClient
from polyweather.data.gamma import GammaClient
from polyweather.domain.brackets import parse_bracket_label
from polyweather.domain.catalog import build_catalogs
from polyweather.domain.models import Unit
from polyweather.domain.slugs import parse_weather_event_slug


async def main() -> None:
    today = datetime.now(UTC).date()
    target_dates = [today, today + timedelta(days=1)]

    async with GammaClient() as gamma:
        events = await gamma.fetch_weather_events(limit=100)
        probes = await gamma.probe_weather_events(
            ["nyc", "los-angeles", "houston", "denver", "seattle"],
            target_dates,
        )

    current_events = [
        event
        for event in events
        if (ref := parse_weather_event_slug(event.slug)) is not None and ref.date >= today
    ]
    markets = [market for event in current_events for market in event.markets]
    print(f"active weather events (all dates): {len(events)}")
    print(f"current/future weather events: {len(current_events)}")
    print(f"current/future weather markets: {len(markets)}")
    print(f"deterministic probes for 5 cities x 2 dates x 2 kinds: {len(probes)} events")
    print(f"probe date range: {target_dates[0]} .. {target_dates[-1]}")

    catalogs = build_catalogs(tuple(current_events))
    catalog_errors = [
        (catalog.event.slug, error) for catalog in catalogs for error in catalog.errors
    ]
    print(f"mapped current events: {len(catalogs)}")
    print(f"catalog/ladder errors: {len(catalog_errors)}")
    for slug, error in catalog_errors[:10]:
        print(f"  {slug}: {error}")

    versions = Counter(market.version for market in markets)
    protocols = Counter(market.market_protocol for market in markets)
    fees = Counter(str(market.fees.get("rate")) for market in markets)
    min_sizes = Counter(str(market.min_order_size) for market in markets)
    ticks = Counter(str(market.tick_size) for market in markets)
    print(f"versions: {dict(versions)}")
    print(f"marketProtocol: {dict(protocols)}")
    print(f"fee rates: {dict(fees)}")
    print(f"min order sizes: {dict(min_sizes)}")
    print(f"tick sizes: {dict(ticks)}")

    bracket_failures: list[tuple[str, str]] = []
    for market in markets:
        if market.label.strip().lower() in {
            "official temperature unavailable",
            "temperature unavailable",
        }:
            continue
        try:
            parse_bracket_label(market.label, default_unit=Unit.C)
        except ValueError as exc:
            bracket_failures.append((market.slug or market.market_id, str(exc)))
    print(f"bracket parse failures: {len(bracket_failures)}")
    for slug, error in bracket_failures[:10]:
        print(f"  {slug}: {error}")

    print("\nfirst current events:")
    for event in current_events[:8]:
        ref = parse_weather_event_slug(event.slug)
        labels = ", ".join(market.label for market in event.markets[:4])
        print(
            f"  {event.slug} | date={ref.date if ref else '?'} | "
            f"markets={len(event.markets)} | {labels}"
        )

    candidate = next(
        (
            market
            for market in markets
            if market.version in {"v1", "v2"}
            and market.token_ids
            and market.accepting_orders
        ),
        None,
    )
    if candidate is None:
        print("\nno v1/v2 market with token ids and accepting orders")
        return

    print("\nbook candidate:")
    print(f"  event: {candidate.event_slug}")
    print(f"  market: {candidate.slug}")
    print(f"  label: {candidate.label}")
    print(f"  conditionId: {candidate.condition_id}")
    print(f"  version={candidate.version!r} protocol={candidate.market_protocol!r}")
    print(f"  fees={candidate.fees} feeSchedule={candidate.fee_schedule}")
    print(f"  positionIds={len(candidate.position_ids)}")
    print(f"  min_order_size={candidate.min_order_size} tick={candidate.tick_size}")

    token_id = candidate.yes_token
    if token_id is None:
        raise RuntimeError("candidate has no binary Yes token")
    async with ClobClient() as clob:
        book = await clob.get_book(token_id)
    print(f"  best bid: {book.best_bid}")
    print(f"  best ask: {book.best_ask}")
    print(f"  mid: {book.mid} spread: {book.spread}")
    print(f"  levels: bids={len(book.bids)} asks={len(book.asks)}")


if __name__ == "__main__":
    asyncio.run(main())
