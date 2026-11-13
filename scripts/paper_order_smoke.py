#!/usr/bin/env python
"""G0 smoke test: paper order and resolution reporting.

The paper leg uses the public Polymarket data client and NautilusTrader's
sandbox execution client. It sends one marketable IOC BUY for a live weather
market, so the fill and commission are simulated by Nautilus, not by this
script. The resolution leg loads a recently closed market and prints the
adapter's resolution metadata and winning token.

Redemption is deliberately not executed here: Polymarket settlement does not
redeem automatically, and ``PolymarketPositionClient`` requires a funded
Deposit Wallet and explicit operator action.
"""

from __future__ import annotations

import argparse
import asyncio
import threading
from datetime import UTC, datetime
from decimal import Decimal

from nautilus_trader.adapters.polymarket import (
    PolymarketDataClientConfig,
    PolymarketDataClientFactory,
    PolymarketDataLoader,
    PolymarketFeeModel,
    PolymarketInstrumentProviderConfig,
)
from nautilus_trader.adapters.sandbox import (
    SandboxExecutionClientConfig,
    SandboxExecutionClientFactory,
)
from nautilus_trader.common import Environment, LoggerConfig, LogLevel
from nautilus_trader.live import LiveNode
from nautilus_trader.model import (
    AccountType,
    BookType,
    Currency,
    InstrumentId,
    Money,
    OmsType,
    OrderSide,
    Price,
    Quantity,
    StrategyId,
    TimeInForce,
    TraderId,
    Venue,
)
from nautilus_trader.trading import Strategy, StrategyConfig

from polyweather.data.clob import ClobClient
from polyweather.data.gamma import GammaClient
from polyweather.domain.slugs import parse_weather_event_slug

PUSD = Currency.from_str("pUSD")
POLYMARKET = Venue("POLYMARKET")


class _PaperBuy(Strategy):
    def __new__(cls, *args: object, **kwargs: object) -> _PaperBuy:
        # The Rust base class exposes a narrow ``__new__``; Python subclasses
        # with their own constructor arguments must allocate normally.
        return super().__new__(cls)

    def __init__(
        self,
        instrument_id: InstrumentId,
        quantity: Decimal,
        done: threading.Event,
    ) -> None:
        super().__init__(StrategyConfig(strategy_id=StrategyId("PAPER-BUY-001")))
        self._instrument_id = instrument_id
        self._quantity = Quantity.from_str(f"{quantity:.6f}")
        self._done = done
        self._submitted = False
        self._book_seen = False
        self._ask: Price | None = None
        self._fill: tuple[Price, Quantity, Money] | None = None

    def on_start(self) -> None:
        self.subscribe_book_deltas(self._instrument_id, BookType.L2_MBP)
        self.subscribe_quotes(self._instrument_id)

    def on_quote(self, quote: object) -> None:
        self._ask = quote.ask_price  # type: ignore[attr-defined]
        self._maybe_submit()

    def on_book_deltas(self, deltas: object) -> None:
        self._book_seen = True
        self._maybe_submit()

    def _maybe_submit(self) -> None:
        if self._submitted or not self._book_seen or self._ask is None:
            return
        ask = self._ask
        if ask.as_double() <= 0:
            return
        self._submitted = True
        self.log.info(f"paper BUY {self._quantity} @ {ask}")
        self.submit_order(
            self.order_factory.limit(
                instrument_id=self._instrument_id,
                order_side=OrderSide.BUY,
                quantity=self._quantity,
                price=ask,
                time_in_force=TimeInForce.IOC,
            ),
        )

    def on_order_filled(self, event: object) -> None:
        self._fill = (event.last_px, event.last_qty, event.commission)  # type: ignore[attr-defined]
        self.log.info(
            f"paper fill px={event.last_px} qty={event.last_qty} "  # type: ignore[attr-defined]
            f"commission={event.commission}",  # type: ignore[attr-defined]
        )
        self._finish()

    def on_order_rejected(self, event: object) -> None:
        self.log.error("paper order rejected")
        self._finish()

    def on_order_denied(self, event: object) -> None:
        self.log.error("paper order denied")
        self._finish()

    def _finish(self) -> None:
        self._done.set()

    @property
    def fill(self) -> tuple[Price, Quantity, Money] | None:
        return self._fill


async def _find_live_market() -> tuple[str, str, str]:
    """Return a current weather event/market slug and protocol.

    Prefer v2, the migration target, but fall back to v1 because v2 books can
    still be empty. The caller prints the chosen protocol so a v1 fallback is
    never presented as v2 paper execution.
    """
    today = datetime.now(UTC).date()
    async with GammaClient() as gamma:
        events = await gamma.fetch_weather_events(limit=100)
    async with ClobClient() as clob:
        for wanted in ("v2", "v1"):
            for event in events:
                ref = parse_weather_event_slug(event.slug)
                if ref is None or ref.date < today:
                    continue
                for market in event.markets[:12]:
                    if market.version != wanted or not market.slug:
                        continue
                    if market.yes_token is None:
                        continue
                    try:
                        book = await clob.get_book(market.yes_token)
                    except Exception:
                        break
                    if book.mid is not None:
                        return wanted, event.slug, market.slug
    raise RuntimeError("no current two-sided v1/v2 weather market found")


async def _run_paper_order(event_slug: str, market_slug: str, *, max_wait_secs: float) -> bool:
    loader = await PolymarketDataLoader.from_market_slug(market_slug)
    instrument_id = loader.instrument.id
    data_config = PolymarketDataClientConfig(
        instrument_config=PolymarketInstrumentProviderConfig(
            event_slugs=[event_slug],
            use_gamma_markets=True,
        ),
        update_instruments_interval_mins=1,
    )
    sandbox_config = SandboxExecutionClientConfig(
        venue=POLYMARKET,
        starting_balances=[Money(1000, PUSD)],
        account_type=AccountType.CASH,
        oms_type=OmsType.NETTING,
        book_type=BookType.L2_MBP,
        fee_model=PolymarketFeeModel(),
        liquidity_consumption=True,
    )
    node = (
        LiveNode.builder(
            "POLYWEATHER-PAPER-SMOKE",
            TraderId.from_str("PAPER-001"),
            Environment.LIVE,
        )
        .with_logging(
            LoggerConfig(
                stdout_level=LogLevel.INFO,
                print_config=False,
            ),
        )
        .with_timeout_connection(20)
        .add_data_client(None, PolymarketDataClientFactory(), data_config)
        .add_simulated_exec_client(
            None,
            SandboxExecutionClientFactory(),
            sandbox_config,
        )
        .build()
    )
    done = threading.Event()
    strategy = _PaperBuy(
        instrument_id,
        Decimal("5"),
        done,
    )
    node.add_strategy(strategy)
    handle = node.handle()
    timeout = threading.Timer(max_wait_secs + 5, handle.stop)
    timeout.daemon = True
    timeout.start()

    def stop_on_done() -> None:
        if done.wait(max_wait_secs + 5):
            handle.stop()

    stopper = threading.Thread(target=stop_on_done, daemon=True)
    stopper.start()
    try:
        await node.run_async()
    finally:
        timeout.cancel()
        node.dispose()
    return strategy.fill is not None


async def _find_resolved_market() -> str:
    async with GammaClient() as gamma:
        events = await gamma.fetch_weather_events(
            closed=True,
            active=None,
            limit=100,
            paginate=False,
            versions=("v2",),
        )
    for event in events:
        for market in event.markets:
            if market.closed and market.slug and market.condition_id:
                return market.slug
    raise RuntimeError("no recently closed v2 weather market found")


async def _report_resolution(market_slug: str) -> dict[str, object]:
    loader = await PolymarketDataLoader.from_market_slug(market_slug)
    metadata = loader.resolution_metadata
    tokens = metadata.get("tokens") or []
    winners = [
        token.get("outcome")
        for token in tokens
        if isinstance(token, dict) and token.get("winner")
    ]
    summary = {
        "market_slug": market_slug,
        "closed": metadata.get("closed"),
        "uma_resolution_status": metadata.get("umaResolutionStatus"),
        "resolution_source": metadata.get("resolutionSource"),
        "winner": winners,
        "tokens": tokens,
    }
    print(f"resolution: {summary}")
    print(
        "redemption: not automatic; settlement leaves the balance in the "
        "Deposit Wallet until PolymarketPositionClient.redeem_position(s) "
        "is called explicitly",
    )
    return summary


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--max-wait",
        type=float,
        default=20.0,
        help="seconds to wait for the paper fill",
    )
    parser.add_argument(
        "--skip-paper",
        action="store_true",
        help="only report resolution metadata",
    )
    parser.add_argument(
        "--skip-resolution",
        action="store_true",
        help="only run the paper order",
    )
    args = parser.parse_args()

    filled = False
    if not args.skip_paper:
        version, event_slug, market_slug = await _find_live_market()
        print(f"paper market ({version}): {event_slug} / {market_slug}")
        filled = await _run_paper_order(
            event_slug,
            market_slug,
            max_wait_secs=args.max_wait,
        )
        print(f"paper fill observed: {filled}")

    if not args.skip_resolution:
        resolved_slug = await _find_resolved_market()
        await _report_resolution(resolved_slug)

    return 0 if filled or args.skip_paper else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
