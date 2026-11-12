"""Phase 0 smoke test: load a live weather market through NautilusTrader."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from nautilus_trader.adapters.polymarket import (
    PolymarketDataClientConfig,
    PolymarketDataLoader,
    PolymarketExecutionClientConfig,
    PolymarketInstrumentProviderConfig,
)
from nautilus_trader.model import BinaryOption

from polyweather.data.gamma import GammaClient
from polyweather.domain.slugs import parse_weather_event_slug


async def find_market_slug() -> tuple[str, str, str, str]:
    """Return market slug, label, protocol version, and selected outcome ID.

    Prefer a current V2 market so the smoke exercises the migration path; fall
    back to v1 when no V2 weather market is listed.
    """
    today = datetime.now(UTC).date()
    async with GammaClient() as gamma:
        events = await gamma.fetch_weather_events(limit=100)
    for wanted in ("v2", "v1"):
        for event in events:
            ref = parse_weather_event_slug(event.slug)
            if ref is None or ref.date < today:
                continue
            for market in event.markets:
                if (
                    market.version == wanted
                    and market.slug
                    and market.token_ids
                    and market.yes_token is not None
                ):
                    return market.slug, market.label, wanted, market.yes_token
    raise RuntimeError("no current v1/v2 weather market with a slug/token id found")


async def main() -> None:
    print(f"nautilus_trader: {__import__('nautilus_trader').__version__}")
    print(f"BinaryOption: {BinaryOption}")

    # Configuration classes are validated even if we don't start a live node yet.
    provider_config = PolymarketInstrumentProviderConfig(load_all=False)
    data_config = PolymarketDataClientConfig(instrument_config=provider_config)
    exec_config = PolymarketExecutionClientConfig(instrument_config=provider_config)
    print(f"provider config: {provider_config}")
    print(f"data config: {type(data_config).__name__}")
    print(f"exec config: {type(exec_config).__name__}")

    slug, label, expected_version, expected_token = await find_market_slug()
    print(f"\nloading market: {slug} (expected version {expected_version})")
    loader = await PolymarketDataLoader.from_market_slug(slug)
    instrument = loader.instrument
    actual_version = str(instrument.info.get("market_version"))
    if actual_version != expected_version:
        raise RuntimeError(
            f"loader version mismatch: expected {expected_version}, got {actual_version}"
        )
    if expected_token not in str(instrument.id):
        raise RuntimeError(
            f"loader selected the wrong outcome ID: {instrument.id} lacks {expected_token}"
        )
    print(f"instrument type: {type(instrument).__name__}")
    print(f"instrument id: {instrument.id}")
    print(f"raw symbol: {instrument.raw_symbol}")
    print(f"currency: {instrument.currency}")
    print(f"price precision: {instrument.price_precision}")
    print(f"size precision: {instrument.size_precision}")
    print(f"price increment: {instrument.price_increment}")
    print(f"size increment: {instrument.size_increment}")
    print(f"min quantity: {instrument.min_quantity}")
    print(f"max quantity: {instrument.max_quantity}")
    print(f"expiration: {instrument.expiration_utc}")
    print(f"outcome: {instrument.outcome}")
    print(f"label: {label}")
    print(f"info: {instrument.info}")
    print(f"resolution metadata: {loader.resolution_metadata}")


if __name__ == "__main__":
    asyncio.run(main())
