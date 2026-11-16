#!/usr/bin/env python
"""Collect CLOB top-of-book quotes and trades from the Polymarket WebSocket.

The NautilusTrader Polymarket adapter owns the socket lifecycle. A small actor
normalizes its ticks and a background writer batches them into Postgres so the
market-data callbacks never block on database I/O.

Example:
    docker compose --env-file .env -f docker/compose.yaml up -d
    .venv/bin/python scripts/collect_wss.py --seconds 30
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import queue
import signal
import threading
import time
from collections import defaultdict
from datetime import UTC, date, datetime
from types import FrameType
from typing import Any
from zoneinfo import ZoneInfo

from nautilus_trader.adapters.polymarket import (
    PolymarketDataClientConfig,
    PolymarketDataClientFactory,
    PolymarketInstrumentProviderConfig,
)
from nautilus_trader.common import DataActor, DataActorConfig, Environment
from nautilus_trader.live import LiveNode
from nautilus_trader.model import ActorId, BookType, ClientId, InstrumentId, TraderId

from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.data.wss import (
    WssTickError,
    book_update_record_from_deltas,
    instrument_id_for_market,
    quote_record_from_tick,
    token_id_from_instrument_id,
    trade_record_from_tick,
)
from polyweather.domain.models import QuoteTickRecord, TradeTickRecord, WssBookUpdateRecord
from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST_TIMEZONES = {
    station.slug_city: ZoneInfo(station.timezone) for station in initial_stations()
}
SHORTLIST = set(SHORTLIST_TIMEZONES)
CLIENT_ID = ClientId.from_str("POLYMARKET")
LOG = logging.getLogger("polyweather.wss")

QueueItem = tuple[str, QuoteTickRecord | TradeTickRecord | WssBookUpdateRecord] | None


def _version_rank(event: GammaEvent) -> int:
    ref = parse_weather_event_slug(event.slug)
    return 0 if ref is not None and ref.version == "v2" else 1


def _has_tradable_market(event: GammaEvent) -> bool:
    return any(
        market.version in {"v1", "v2"} and market.condition_id and market.yes_token is not None
        for market in event.markets
    )


def _tracked_events(
    events: tuple[GammaEvent, ...],
    *,
    now: datetime | None = None,
) -> tuple[GammaEvent, ...]:
    """Select the current and next open event by each city's local date.

    During the v1→v2 migration a city/date can exist in both protocols. Keep
    both tradable versions for the current and next date of each city/kind;
    they have distinct outcome tokens and books.
    """
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local_today = {
        city: now.astimezone(timezone).date() for city, timezone in SHORTLIST_TIMEZONES.items()
    }
    by_date: dict[tuple[str, str, date], list[GammaEvent]] = defaultdict(list)
    for event in events:
        ref = parse_weather_event_slug(event.slug)
        if (
            ref is None
            or ref.city_slug not in SHORTLIST
            or ref.date < local_today[ref.city_slug]
            or not _has_tradable_market(event)
        ):
            continue
        by_date[(ref.city_slug, ref.kind, ref.date)].append(event)

    candidates: dict[tuple[str, str], dict[date, list[GammaEvent]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for (city, kind, target_date), rows in by_date.items():
        candidates[(city, kind)][target_date].extend(rows)

    selected: list[GammaEvent] = []
    for rows_by_date in candidates.values():
        # Both protocol versions can trade on the same date; keep both for the
        # current and next dates rather than silently dropping v1 liquidity.
        for target_date in sorted(rows_by_date)[:2]:
            rows = sorted(
                rows_by_date[target_date],
                key=lambda event: (
                    _version_rank(event),
                    event.event_id or event.slug or "",
                ),
            )
            selected.extend(rows)
    return tuple(selected)


def _subscriptions(
    events: tuple[GammaEvent, ...],
) -> tuple[list[str], dict[str, str], dict[str, str | None]]:
    event_slugs: set[str] = set()
    token_by_instrument: dict[str, str] = {}
    market_by_token: dict[str, str | None] = {}
    for event in events:
        if event.slug:
            event_slugs.add(event.slug)
        for market in event.markets:
            if market.version not in {"v1", "v2"} or not market.condition_id:
                continue
            token_id = market.yes_token
            if token_id is None:
                continue
            instrument_id = instrument_id_for_market(market.condition_id, token_id)
            token_by_instrument[instrument_id] = token_id
            market_by_token[token_id] = market.market_id or None
    return sorted(event_slugs), token_by_instrument, market_by_token


class TickWriter:
    """Batching Postgres writer owned by a daemon thread."""

    def __init__(
        self,
        dsn: str,
        *,
        batch_size: int = 200,
        flush_seconds: float = 1.0,
        retry_seconds: float = 2.0,
    ) -> None:
        self._dsn = dsn
        self._batch_size = batch_size
        self._flush_seconds = flush_seconds
        self._retry_seconds = retry_seconds
        self._queue: queue.Queue[QueueItem] = queue.Queue(maxsize=200_000)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="polyweather-wss-writer",
            daemon=True,
        )
        self._thread.start()

    def enqueue_quote(self, record: QuoteTickRecord) -> None:
        self._put(("q", record))

    def enqueue_trade(self, record: TradeTickRecord) -> None:
        self._put(("t", record))

    def enqueue_book_update(self, record: WssBookUpdateRecord) -> None:
        self._put(("b", record))

    def _put(self, item: QueueItem) -> None:
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            LOG.error("tick writer queue full; dropping record")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            LOG.error("tick writer did not stop within 10s")

    def _run(self) -> None:
        quotes: list[QuoteTickRecord] = []
        trades: list[TradeTickRecord] = []
        book_updates: list[WssBookUpdateRecord] = []
        while not self._stop.is_set():
            try:
                with PostgresStore(self._dsn) as store:
                    self._consume(store, quotes, trades, book_updates)
            except Exception:
                LOG.exception(
                    "WSS writer database error; retrying in %ss",
                    self._retry_seconds,
                )
                self._stop.wait(self._retry_seconds)
        if quotes or trades or book_updates or not self._queue.empty():
            LOG.error(
                "WSS writer stopped with %s quotes, %s trades, %s book updates, "
                "and %s queued unflushed",
                len(quotes),
                len(trades),
                len(book_updates),
                self._queue.qsize(),
            )

    def _consume(
        self,
        store: PostgresStore,
        quotes: list[QuoteTickRecord],
        trades: list[TradeTickRecord],
        book_updates: list[WssBookUpdateRecord],
    ) -> None:
        last_flush = time.monotonic()
        while not self._stop.is_set():
            timeout = max(
                0.0,
                self._flush_seconds - (time.monotonic() - last_flush),
            )
            try:
                item = self._queue.get(timeout=min(timeout, 0.25))
            except queue.Empty:
                item = None
            self._append(item, quotes, trades, book_updates)
            if (
                len(quotes) + len(trades) + len(book_updates) >= self._batch_size
                or time.monotonic() - last_flush >= self._flush_seconds
            ):
                self._flush(store, quotes, trades, book_updates)
                last_flush = time.monotonic()
        # Drain records accepted just before shutdown.
        while True:
            try:
                self._append(self._queue.get_nowait(), quotes, trades, book_updates)
            except queue.Empty:
                break
        self._flush(store, quotes, trades, book_updates)

    @staticmethod
    def _append(
        item: QueueItem,
        quotes: list[QuoteTickRecord],
        trades: list[TradeTickRecord],
        book_updates: list[WssBookUpdateRecord],
    ) -> None:
        if item is None:
            return
        kind, record = item
        if kind == "q":
            quotes.append(record)  # type: ignore[arg-type]
        elif kind == "t":
            trades.append(record)  # type: ignore[arg-type]
        else:
            book_updates.append(record)  # type: ignore[arg-type]

    @staticmethod
    def _flush(
        store: PostgresStore,
        quotes: list[QuoteTickRecord],
        trades: list[TradeTickRecord],
        book_updates: list[WssBookUpdateRecord],
    ) -> None:
        if not quotes and not trades and not book_updates:
            return
        try:
            written_quotes = store.record_quote_ticks(quotes)
            written_trades = store.record_trade_ticks(trades)
            written_books = store.record_wss_book_updates(book_updates)
            if quotes or trades:
                received = [record.received_at for record in quotes]
                received.extend(record.received_at for record in trades)
                lag_s = max(
                    int((record.received_at - record.observed_at).total_seconds())
                    for record in (*quotes, *trades)
                )
                store.record_health(
                    "wss",
                    last_ts=max(received),
                    status="ok",
                    lag_s=lag_s,
                )
            if book_updates:
                latest = max(book_updates, key=lambda record: record.received_at)
                store.record_health(
                    "wss_book",
                    last_ts=latest.received_at,
                    status="ok",
                    lag_s=max(
                        0,
                        int((latest.received_at - latest.observed_at).total_seconds()),
                    ),
                )
            store.commit()
            LOG.debug(
                "wss flush quotes=%s trades=%s books=%s written_quotes=%s "
                "written_trades=%s written_books=%s",
                len(quotes),
                len(trades),
                len(book_updates),
                written_quotes,
                written_trades,
                written_books,
            )
        except Exception:
            with contextlib.suppress(Exception):
                store.conn.rollback()
            with contextlib.suppress(Exception):
                store.record_health(
                    "wss",
                    last_ts=None,
                    status="error",
                    lag_s=None,
                )
                if book_updates:
                    store.record_health(
                        "wss_book",
                        last_ts=None,
                        status="error",
                        lag_s=None,
                    )
                store.commit()
            LOG.exception("failed to persist WSS tick batch; will retry")
            raise
        quotes.clear()
        trades.clear()
        book_updates.clear()


class TickActor(DataActor):
    """Subscribe to the selected Polymarket instruments and persist their ticks."""

    def __new__(cls, *args: Any, **kwargs: Any) -> TickActor:
        return super().__new__(cls)

    def __init__(
        self,
        *,
        actor_id: str,
        dsn: str,
        token_by_instrument: dict[str, str],
        market_by_token: dict[str, str | None],
    ) -> None:
        super().__init__(DataActorConfig(actor_id=ActorId.from_str(actor_id)))
        self._dsn = dsn
        self._token_by_instrument = token_by_instrument
        self._market_by_token = market_by_token
        self._instrument_ids = [
            InstrumentId.from_str(instrument_id) for instrument_id in token_by_instrument
        ]
        self._writer: TickWriter | None = None

    def on_start(self) -> None:
        self._writer = TickWriter(self._dsn)
        self.log.info(f"subscribing to {len(self._instrument_ids)} instruments via {CLIENT_ID}")
        if self._instrument_ids:
            self.subscribe_quotes(self._instrument_ids, client_id=CLIENT_ID)
            self.subscribe_trades(self._instrument_ids, client_id=CLIENT_ID)
            self.subscribe_book_deltas(
                self._instrument_ids,
                BookType.L2_MBP,
                client_id=CLIENT_ID,
            )

    def on_stop(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None

    def on_quote(self, quote: Any) -> None:
        if self._writer is None:
            return
        instrument_id = str(quote.instrument_id)
        token_id = self._token_by_instrument.get(instrument_id)
        if token_id is None:
            try:
                token_id = token_id_from_instrument_id(instrument_id)
            except WssTickError:
                self.log.warning(f"quote for unknown instrument {instrument_id}")
                return
        try:
            record = quote_record_from_tick(
                quote,
                token_id=token_id,
                instrument_id=instrument_id,
                market_id=self._market_by_token.get(token_id),
            )
        except WssTickError:
            self.log.exception(f"invalid quote tick for {instrument_id}")
            return
        self._writer.enqueue_quote(record)

    def on_trade(self, trade: Any) -> None:
        if self._writer is None:
            return
        instrument_id = str(trade.instrument_id)
        token_id = self._token_by_instrument.get(instrument_id)
        if token_id is None:
            try:
                token_id = token_id_from_instrument_id(instrument_id)
            except WssTickError:
                self.log.warning(f"trade for unknown instrument {instrument_id}")
                return
        try:
            record = trade_record_from_tick(
                trade,
                token_id=token_id,
                instrument_id=instrument_id,
                market_id=self._market_by_token.get(token_id),
            )
        except WssTickError:
            self.log.exception(f"invalid trade tick for {instrument_id}")
            return
        self._writer.enqueue_trade(record)

    def on_book_deltas(self, deltas: Any) -> None:
        if self._writer is None:
            return
        instrument_id = str(deltas.instrument_id)
        token_id = self._token_by_instrument.get(instrument_id)
        if token_id is None:
            try:
                token_id = token_id_from_instrument_id(instrument_id)
            except WssTickError:
                self.log.warning(f"book delta for unknown instrument {instrument_id}")
                return
        self._writer.enqueue_book_update(
            book_update_record_from_deltas(
                deltas,
                token_id=token_id,
                instrument_id=instrument_id,
                market_id=self._market_by_token.get(token_id),
            )
        )


async def _discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
    async with GammaClient(timeout=30) as gamma:
        events = await gamma.fetch_weather_events(limit=100, max_pages=30)
    selected = _tracked_events(events)
    return _subscriptions(selected)


def _handle_signal(handle: Any, signum: int, frame: FrameType | None) -> None:
    del frame
    LOG.info("received signal %s; stopping", signum)
    handle.stop()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--seconds",
        type=float,
        default=0,
        help="stop after this many seconds (default: run until SIGTERM)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print subscriptions and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    event_slugs, token_by_instrument, market_by_token = await _discover()
    if not token_by_instrument:
        LOG.error("no active shortlisted v1/v2 markets found")
        return 1
    LOG.info(
        "discovered events=%s instruments=%s markets=%s",
        len(event_slugs),
        len(token_by_instrument),
        len(set(market_by_token.values())),
    )
    if args.dry_run:
        for instrument_id, token_id in list(token_by_instrument.items())[:10]:
            print(f"{token_id} {instrument_id}")
        print(f"event_slugs={event_slugs}")
        return 0

    # Load instruments by their condition/token IDs. v2 markets are listed in
    # Gamma but their event and market slug endpoints return empty during the
    # migration; passing event slugs makes the adapter warn and leave those
    # instruments unloaded. The subscription set is already fully resolved.
    provider_config = PolymarketInstrumentProviderConfig(
        load_ids=[InstrumentId.from_str(instrument_id) for instrument_id in token_by_instrument],
        use_gamma_markets=True,
    )
    data_config = PolymarketDataClientConfig(
        instrument_config=provider_config,
        update_instruments_interval_mins=1,
    )
    node = (
        LiveNode.builder(
            "POLYWEATHER-WSS",
            TraderId.from_str("POLYWEATHER-WSS-000"),
            Environment.LIVE,
        )
        .with_timeout_connection(20)
        .add_data_client(None, PolymarketDataClientFactory(), data_config)
        .build()
    )
    node.add_actor(
        TickActor(
            actor_id="POLYWEATHER-WSS-001",
            dsn=args.dsn,
            token_by_instrument=token_by_instrument,
            market_by_token=market_by_token,
        )
    )
    handle = node.handle()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda sig, frame: _handle_signal(handle, sig, frame))
    stopper = threading.Timer(args.seconds, handle.stop) if args.seconds > 0 else None
    if stopper is not None:
        stopper.daemon = True
        stopper.start()
    try:
        await node.run_async()
    finally:
        if stopper is not None:
            stopper.cancel()
        node.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
