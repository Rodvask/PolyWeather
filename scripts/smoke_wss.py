#!/usr/bin/env python
"""Phase 0 smoke test: stream a live weather market through NautilusTrader.

This uses the Rust-native Polymarket data client (public market channel, no
credentials) and Nautilus ``DataTester`` to subscribe to book/quote/trade data.
"""

from __future__ import annotations

import argparse
import asyncio
import threading
from datetime import UTC, datetime

from nautilus_trader.adapters.polymarket import (
    PolymarketDataClientConfig,
    PolymarketDataClientFactory,
    PolymarketDataLoader,
    PolymarketInstrumentProviderConfig,
)
from nautilus_trader.common import Environment
from nautilus_trader.live import LiveNode
from nautilus_trader.model import ClientId, TraderId
from nautilus_trader.testkit import DataTesterConfig

from polyweather.data.clob import ClobClient
from polyweather.data.gamma import GammaClient
from polyweather.domain.slugs import parse_weather_event_slug


async def find_event() -> tuple[str, str]:
    today = datetime.now(UTC).date()
    async with GammaClient() as gamma:
        events = await gamma.fetch_weather_events(limit=100)

    async with ClobClient() as clob:
        for event in events:
            ref = parse_weather_event_slug(event.slug)
            if ref is None or ref.kind != "highest" or ref.date < today:
                continue
            best: tuple[float, str] | None = None
            for market in event.markets[:12]:
                token_id = market.yes_token
                if market.version not in {"v1", "v2"} or not market.slug or token_id is None:
                    continue
                try:
                    book = await clob.get_book(token_id)
                except Exception:
                    break
                mid = book.mid
                if mid is None:
                    continue
                score = abs(float(mid) - 0.5)
                if best is None or score < best[0]:
                    best = (score, market.slug)
            if best is not None:
                return event.slug, best[1]
    raise RuntimeError("no current two-sided v1/v2 weather market found")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=20, help="stream duration")
    args = parser.parse_args()

    event_slug, market_slug = await find_event()
    loader = await PolymarketDataLoader.from_market_slug(market_slug)
    instrument = loader.instrument
    print(f"event={event_slug}")
    print(f"market={market_slug}")
    print(f"instrument={instrument.id}")

    config = PolymarketDataClientConfig(
        instrument_config=PolymarketInstrumentProviderConfig(
            event_slugs=[event_slug],
            use_gamma_markets=True,
        ),
        update_instruments_interval_mins=1,
    )
    node = (
        LiveNode.builder(
            "POLYWEATHER-WSS-SMOKE",
            TraderId.from_str("SMOKE-001"),
            Environment.LIVE,
        )
        .with_timeout_connection(20)
        .add_data_client(None, PolymarketDataClientFactory(), config)
        .build()
    )
    node.add_builtin_actor(
        "DataTester",
        DataTesterConfig(
            client_id=ClientId.from_str("POLYMARKET"),
            instrument_ids=[instrument.id],
            subscribe_book_deltas=True,
            subscribe_quotes=True,
            subscribe_trades=True,
            subscribe_instrument=True,
            manage_book=True,
            book_levels_to_print=5,
            log_data=True,
            stats_interval_secs=5,
        ),
    )

    handle = node.handle()
    stopper = threading.Timer(args.seconds, handle.stop)
    stopper.daemon = True
    stopper.start()
    try:
        await node.run_async()
    finally:
        stopper.cancel()
        node.dispose()
    print("stream stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
