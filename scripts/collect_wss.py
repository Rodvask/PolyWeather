#!/usr/bin/env python
"""Collect CLOB quotes, trades, and periodic L2 snapshots.

The collector talks directly to Polymarket's public market WebSocket:
``book`` messages carry a full L2 snapshot per token, ``price_change``
messages carry single-level updates, and ``last_trade_price`` messages carry
trades. A local L2 book per token turns those messages into top-of-book
``quote_ticks`` conflated to at most one row per token per
``--quote-seconds``, ``trade_ticks``, and at most one full-book
``wss_book_updates`` snapshot per token per ``--snapshot-seconds`` while the
book changed. A background writer batches them into Postgres so the socket
callback never blocks on database I/O.

The connection is re-established with backoff and every reconnect re-runs
discovery before resubscribing, so daily market roll keeps working. While a
connection stays open, discovery is re-run every ``--rediscover-minutes`` and
the new outcome ids are subscribed on the same socket (the market stream
accepts incremental ``subscribe`` / ``unsubscribe`` frames), so a daily roll
never depends on a reconnect. Pending quote and snapshot state is stored on a
timer, so a token that goes quiet does not keep its last state unpublished. A
message that fails is logged and counted, forgets the books it may have
half-applied when it can mutate them, and never ends the stream. A forgotten
book is re-requested on the open socket -- the venue only answers a new
subscription with a book, and the connection stays up for hours -- so the
token leaves and rejoins the subscription; a failing timer flush is logged and
retried, and shutdown always forces the last flush and closes the writer.

Example:
    docker compose --env-file .env -f docker/compose.yaml up -d
    .venv/bin/python scripts/collect_wss.py --seconds 30
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import queue
import random
import signal
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.data.wss import (
    DEFAULT_SNAPSHOT_SECONDS,
    MARKET_WS_URL,
    PING_INTERVAL_S,
    WssTickError,
    book_levels_from_message,
    book_snapshot_record,
    decode_messages,
    instrument_id_for_market,
    millis_to_datetime,
    price_change_levels,
    quote_record_from_top,
    subscription_frame,
    trade_record_from_message,
)
from polyweather.domain.models import (
    QuoteTickRecord,
    TradeTickRecord,
    WssBookLevel,
    WssBookUpdateRecord,
)
from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.domain.stations import initial_stations
from polyweather.ops.wss_book import ReplayedBook
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST_TIMEZONES = {
    station.slug_city: ZoneInfo(station.timezone) for station in initial_stations()
}
SHORTLIST = set(SHORTLIST_TIMEZONES)
LOG = logging.getLogger("polyweather.wss")
MAX_FRAME_BYTES = 8 * 1024 * 1024
MAX_BACKOFF_S = 60.0
MAX_BACKOFF_EXPONENT = 6
"""Largest exponent fed to ``2 ** attempt``: 2 ** 6 = 64 >= MAX_BACKOFF_S."""
READ_IDLE_TIMEOUT_S = 60.0
"""Close a connection that receives no frame (heartbeat replies included)."""
STABLE_CONNECTION_S = 60.0
DEFAULT_QUOTE_SECONDS = 10.0
FLUSH_INTERVAL_S = 1.0
"""How often pending quote/snapshot state is stored without a new message."""
DEFAULT_REDISCOVER_MINUTES = 60.0
"""How often markets are re-discovered on an open connection."""
BOOK_MUTATING_EVENTS = frozenset({"book", "price_change"})
"""Events whose handler applies levels to the local book."""
REFETCH_INTERVAL_S = 30.0
"""Minimum seconds between two book re-requests for the same token."""
REFETCH_POLL_S = 1.0
"""How often an open connection looks for a book it must re-request."""

QueueItem = tuple[str, QuoteTickRecord | TradeTickRecord | WssBookUpdateRecord] | None
TopOfBook = tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]
PendingTop = tuple[TopOfBook, datetime]


def _may_have_mutated_the_book(event_type: Any) -> bool:
    """Report whether a failed event may have half-applied book levels.

    ``event_type`` comes straight from the wire and need not be hashable, so
    the membership test compares instead of hashing it: a set lookup would
    raise from the handler that is already reporting a failure.
    """
    return any(event_type == event for event in BOOK_MUTATING_EVENTS)


def backoff_delay(attempt: int) -> float:
    """Return the reconnect delay for a failed connection attempt.

    Exponential from one second with jitter, capped so an outage does not spin
    and many collectors do not reconnect in lockstep. The exponent is capped
    too: ``2.0 ** attempt`` overflows a float long before an outage ends.
    """
    base = min(MAX_BACKOFF_S, 2.0 ** min(attempt, MAX_BACKOFF_EXPONENT))
    return base * random.uniform(0.8, 1.0)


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


@dataclass(slots=True)
class TrackedToken:
    """Local L2 book and write-throttle state for one outcome token."""

    token_id: str
    instrument_id: str
    market_id: str | None
    book: ReplayedBook = field(default_factory=ReplayedBook)
    initialized: bool = False
    top: TopOfBook | None = None
    pending: PendingTop | None = None
    last_quote_at: datetime | None = None
    changed: bool = False
    changed_at: datetime | None = None
    last_snapshot_at: datetime | None = None


class BookCache:
    """Turn raw market-channel messages into ticks and throttled snapshots.

    The book is built from the venue's own ``book`` snapshots plus
    ``price_change`` levels. A price change that arrives before the first book
    of a connection is ignored: applying it to an unknown book would fabricate
    state we never observed.

    Quotes are conflated: at most one row per token per ``quote_seconds``, and
    a top-of-book change inside the interval stays pending until the interval
    elapses. ``flush_pending`` stores that state on a timer, so a token that
    goes quiet still gets its last observed state stored, with the venue time
    it was observed at.
    """

    def __init__(
        self,
        writer: Any,
        *,
        snapshot_seconds: float = DEFAULT_SNAPSHOT_SECONDS,
        quote_seconds: float = DEFAULT_QUOTE_SECONDS,
    ) -> None:
        if snapshot_seconds <= 0:
            raise ValueError("snapshot_seconds must be positive")
        if quote_seconds <= 0:
            raise ValueError("quote_seconds must be positive")
        self._writer = writer
        self._snapshot_seconds = snapshot_seconds
        self._quote_seconds = quote_seconds
        self._tokens: dict[str, TrackedToken] = {}
        self.handler_errors: Counter[str] = Counter()
        """Non-WssTickError handler failures per event type, kept for reporting."""
        self._refetch: dict[str, datetime | None] = {}
        """Forgotten tokens waiting for a fresh ``book``, with their last request.

        ``None`` means the token is queued and has not been asked for yet; see
        ``take_refetch_tokens``.
        """

    def start_connection(
        self,
        token_by_instrument: dict[str, str],
        market_by_token: dict[str, str | None],
    ) -> None:
        """Refresh the tracked token set and reset book state for a new socket.

        The snapshot throttle is kept across reconnects, so a reconnect cannot
        write an extra snapshot inside the interval; the book itself is reset
        because the venue re-sends it after the subscription. The quote
        throttle is not kept: the first quote of a connection is stored
        immediately.
        """
        self._tokens = {
            token_id: TrackedToken(
                token_id=token_id,
                instrument_id=instrument_id,
                market_id=market_by_token.get(token_id),
                last_snapshot_at=(
                    self._tokens[token_id].last_snapshot_at
                    if token_id in self._tokens
                    else None
                ),
            )
            for instrument_id, token_id in token_by_instrument.items()
        }
        # This connection's subscription frame makes the venue send a book for
        # every token, so a request queued for the closed socket is pointless.
        self._refetch = {}

    def update_subscriptions(
        self,
        token_by_instrument: dict[str, str],
        market_by_token: dict[str, str | None],
    ) -> tuple[list[str], list[str]]:
        """Track added outcome tokens and drop removed ones on an open socket.

        Books and throttles of the tokens that stay subscribed are kept: the
        venue sends a book snapshot for each newly subscribed token, so only
        those start uninitialized. A removed token never speaks on this
        connection again, so its last observed state is stored before its book
        is dropped; a failing store is logged rather than raised, because the
        caller still needs ``(added, removed)`` for its incremental frames.
        Returns ``(added, removed)`` token ids for the caller's incremental
        subscription frames.
        """
        previous = self._tokens
        tracked: dict[str, TrackedToken] = {}
        for instrument_id, token_id in token_by_instrument.items():
            token = previous.get(token_id)
            market_id = market_by_token.get(token_id)
            if token is None:
                token = TrackedToken(
                    token_id=token_id,
                    instrument_id=instrument_id,
                    market_id=market_id,
                )
            else:
                token.instrument_id = instrument_id
                token.market_id = market_id
            tracked[token_id] = token
        self._tokens = tracked
        # A token that is no longer subscribed cannot be re-requested, and an
        # added token gets its book from the subscribe frame.
        self._refetch = {
            token_id: requested_at
            for token_id, requested_at in self._refetch.items()
            if token_id in tracked
        }
        added = sorted(token_id for token_id in tracked if token_id not in previous)
        removed = sorted(token_id for token_id in previous if token_id not in tracked)
        try:
            self._flush_tokens(
                [previous[token_id] for token_id in removed],
                now=datetime.now(UTC),
                force=True,
            )
        except Exception:
            # Losing the delta would leave the caller's subscription frames and
            # the tracked tokens out of step; the dropped token's last rows are
            # the only thing this store failure can cost.
            LOG.exception("failed to flush the state of removed tokens %s", removed)
        return added, removed

    def handle(self, message: dict[str, Any], *, received_at: datetime) -> None:
        """Dispatch one decoded message; unknown event types are ignored."""
        event_type = message.get("event_type")
        # A book-mutating handler may apply part of its levels before it fails,
        # and the pending top it leaves behind was read from that half-applied
        # book. Snapshotting the pending state before the handler lets the
        # failure path store only a top an earlier message observed.
        mutating = _may_have_mutated_the_book(event_type)
        pending_before = self._pending_tops(message) if mutating else {}
        try:
            if event_type == "book":
                self._on_book(message, received_at=received_at)
            elif event_type == "price_change":
                self._on_price_change(message, received_at=received_at)
            elif event_type == "last_trade_price":
                self._on_last_trade(message, received_at=received_at)
            else:
                LOG.debug("ignoring market event %s", event_type)
        except WssTickError:
            LOG.warning("invalid market event %s: %s", event_type, message, exc_info=True)
            self._forget_books(
                message,
                received_at=received_at,
                pending_before=pending_before,
            )
        except Exception:
            # One malformed message must not end the stream. A ``book`` or
            # ``price_change`` that fails may have applied part of its levels,
            # and the venue does not resend a book until a new subscription, so
            # those books are forgotten instead of being stored half-applied.
            # Other events only read the book, so it is kept.
            key = str(event_type)
            self.handler_errors[key] += 1
            LOG.exception(
                "failed to process market event %s (%s such failures)",
                event_type,
                self.handler_errors[key],
            )
            if mutating:
                self._forget_books(
                    message,
                    received_at=received_at,
                    pending_before=pending_before,
                )

    @staticmethod
    def _affected_token_ids(message: dict[str, Any]) -> list[str]:
        """Return the token ids a message names, as the forget path reads them."""
        changes = message.get("price_changes")
        asset_ids = [message.get("asset_id")]
        if isinstance(changes, list):
            asset_ids += [c.get("asset_id") for c in changes if isinstance(c, dict)]
        # A message can name one asset twice; handle each affected token once.
        return list(dict.fromkeys(str(asset_id) for asset_id in asset_ids))

    def _pending_tops(self, message: dict[str, Any]) -> dict[str, PendingTop]:
        """Return the pending top of book of every token a message can affect."""
        pending: dict[str, PendingTop] = {}
        for token_id in self._affected_token_ids(message):
            token = self._tokens.get(token_id)
            if token is not None and token.pending is not None:
                pending[token_id] = token.pending
        return pending

    def _forget_books(
        self,
        message: dict[str, Any],
        *,
        received_at: datetime,
        pending_before: Mapping[str, PendingTop],
    ) -> None:
        """Drop books a failed message may have half-applied until the next ``book``.

        Everything derived from the book is cleared too, so a timer flush cannot
        store a snapshot of the emptied book or a top of book whose level the
        failed message dropped. A pending top of book that predates the failed
        message is the exception: a message that succeeded observed it at its
        own venue time, so it is stored before the book it was read from is
        dropped. The top the failed message set itself is dropped with that
        book, because it was read from the levels that may be half applied. The
        token is queued for a book re-request, because nothing else asks the
        venue for one and the connection stays open for hours.
        """
        for token_id in self._affected_token_ids(message):
            token = self._tokens.get(token_id)
            if token is None:
                continue
            observed = pending_before.get(token_id)
            if observed is not None:
                token.pending = observed
                try:
                    self._emit_pending_quote(token, received_at=received_at, force=True)
                except Exception:
                    # The book is forgotten either way: a failing writer must not
                    # turn this handler into the failure that ends the stream.
                    LOG.exception("failed to store the pending quote of %s", token.token_id)
            token.book = ReplayedBook()
            token.initialized = False
            token.pending = None
            token.changed = False
            token.changed_at = None
            self._refetch.setdefault(token.token_id, None)

    def take_refetch_tokens(self, *, now: datetime) -> list[str]:
        """Return the tokens whose book must be re-requested, and rate-limit them.

        A failed ``book`` or ``price_change`` resets the local book and the
        venue does not resend one by itself, so the token would stay dark until
        the next reconnect. The market channel answers a subscription for an
        asset it did not track with a fresh ``book``, so the connection leaves
        the subscription and joins it again; a token that keeps failing is
        asked for at most once per ``REFETCH_INTERVAL_S`` instead of on every
        failed message.
        """
        due = [
            token_id
            for token_id, requested_at in self._refetch.items()
            if requested_at is None or (now - requested_at).total_seconds() >= REFETCH_INTERVAL_S
        ]
        for token_id in due:
            self._refetch[token_id] = now
        return sorted(due)

    def _token(self, token_id: Any) -> TrackedToken | None:
        token = self._tokens.get(str(token_id))
        if token is None:
            LOG.debug("ignoring message for untracked token %s", token_id)
        return token

    def _on_book(self, message: dict[str, Any], *, received_at: datetime) -> None:
        token = self._token(message.get("asset_id"))
        if token is None:
            return
        levels = book_levels_from_message(message)
        observed_at = millis_to_datetime(message.get("timestamp"))
        token.book.apply_snapshot(levels)
        token.initialized = True
        # The venue sent the book this token was waiting for.
        self._refetch.pop(token.token_id, None)
        token.changed = True
        token.changed_at = observed_at
        self._maybe_emit_quote(token, observed_at=observed_at, received_at=received_at)
        self._maybe_snapshot(token, observed_at=observed_at, received_at=received_at)

    def _on_price_change(self, message: dict[str, Any], *, received_at: datetime) -> None:
        observed_at = millis_to_datetime(message.get("timestamp"))
        for token_id, level in price_change_levels(message):
            token = self._token(token_id)
            if token is None or not token.initialized:
                continue
            changed = self._apply_level(token, level)
            if changed:
                token.changed = True
                token.changed_at = observed_at
            self._maybe_emit_quote(token, observed_at=observed_at, received_at=received_at)
            if changed:
                self._maybe_snapshot(
                    token,
                    observed_at=observed_at,
                    received_at=received_at,
                )

    def _on_last_trade(self, message: dict[str, Any], *, received_at: datetime) -> None:
        token = self._token(message.get("asset_id"))
        if token is None:
            return
        record = trade_record_from_message(
            message,
            token_id=token.token_id,
            instrument_id=token.instrument_id,
            market_id=token.market_id,
            received_at=received_at,
        )
        self._writer.enqueue_trade(record)
        if token.initialized:
            # A trade is the next message for this token: it can flush a top of
            # book that was suppressed inside the quote interval.
            self._maybe_emit_quote(
                token,
                observed_at=record.observed_at,
                received_at=received_at,
            )

    @staticmethod
    def _apply_level(token: TrackedToken, level: WssBookLevel) -> bool:
        """Apply one price level and report whether the book actually changed."""
        price = Decimal(level.price)
        size = Decimal(level.size)
        side_book = token.book.bids if level.side == "BUY" else token.book.asks
        changed = price in side_book if size <= 0 else side_book.get(price) != size
        token.book.apply_level(level)
        return changed

    @staticmethod
    def _top_of_book(token: TrackedToken) -> TopOfBook:
        best_bid = token.book.best_bid
        best_ask = token.book.best_ask
        return (
            best_bid,
            None if best_bid is None else token.book.bids[best_bid],
            best_ask,
            None if best_ask is None else token.book.asks[best_ask],
        )

    def _maybe_emit_quote(
        self,
        token: TrackedToken,
        *,
        observed_at: datetime,
        received_at: datetime,
    ) -> None:
        """Store the current top of book at most once per quote interval.

        A top-of-book change inside the interval is kept pending together with
        the venue time of that state, and stored once the interval elapsed.
        That trailing edge keeps the last observed state without a row per book
        churn.
        """
        top = self._top_of_book(token)
        if top == token.top:
            # The stored state is already the current one; nothing is pending.
            token.pending = None
            return
        pending = token.pending
        if pending is None or pending[0] != top:
            token.pending = (top, observed_at)
        self._emit_pending_quote(token, received_at=received_at)

    def _emit_pending_quote(
        self,
        token: TrackedToken,
        *,
        received_at: datetime,
        force: bool = False,
    ) -> bool:
        """Store the pending top of book if its interval elapsed."""
        pending = token.pending
        if pending is None:
            return False
        if not force and token.last_quote_at is not None:
            elapsed = (received_at - token.last_quote_at).total_seconds()
            if elapsed < self._quote_seconds:
                return False
        best_bid, bid_size, best_ask, ask_size = pending[0]
        token.top = pending[0]
        token.last_quote_at = received_at
        token.pending = None
        self._writer.enqueue_quote(
            quote_record_from_top(
                token_id=token.token_id,
                instrument_id=token.instrument_id,
                market_id=token.market_id,
                best_bid=best_bid,
                bid_size=bid_size,
                best_ask=best_ask,
                ask_size=ask_size,
                observed_at=pending[1],
                received_at=received_at,
            )
        )
        return True

    def _maybe_snapshot(
        self,
        token: TrackedToken,
        *,
        observed_at: datetime,
        received_at: datetime,
    ) -> None:
        if self._snapshot_due(token, received_at=received_at):
            self._emit_snapshot(token, observed_at=observed_at, received_at=received_at)

    def _snapshot_due(self, token: TrackedToken, *, received_at: datetime) -> bool:
        if not token.changed:
            return False
        if token.last_snapshot_at is None:
            return True
        elapsed = (received_at - token.last_snapshot_at).total_seconds()
        return elapsed >= self._snapshot_seconds

    def _emit_snapshot(
        self,
        token: TrackedToken,
        *,
        observed_at: datetime,
        received_at: datetime,
    ) -> None:
        self._writer.enqueue_book_update(
            book_snapshot_record(
                token_id=token.token_id,
                instrument_id=token.instrument_id,
                market_id=token.market_id,
                bids=token.book.bids,
                asks=token.book.asks,
                observed_at=observed_at,
                received_at=received_at,
            )
        )
        token.last_snapshot_at = received_at
        token.changed = False
        token.changed_at = None

    def flush_pending(self, *, now: datetime, force: bool = False) -> int:
        """Store pending quote and snapshot state whose interval elapsed.

        A quiet token produces no message, so its last observed state would
        otherwise stay pending until the token speaks again or the connection
        ends. Each record keeps the venue time of the state it describes and
        gets ``now`` as ``received_at``. ``force`` ignores the throttles, which
        the clean-shutdown flush and a dropped subscription use to store the
        last observed state.
        """
        return self._flush_tokens(self._tokens.values(), now=now, force=force)

    def _flush_tokens(
        self,
        tokens: Iterable[TrackedToken],
        *,
        now: datetime,
        force: bool = False,
    ) -> int:
        """Store the pending state of ``tokens``, skipping uninitialized books."""
        flushed = 0
        for token in tokens:
            if not token.initialized:
                # A reset or not yet snapshotted book holds no observed levels:
                # storing it would fabricate an empty book.
                continue
            if self._emit_pending_quote(token, received_at=now, force=force):
                flushed += 1
            if not token.changed or token.changed_at is None:
                continue
            if force or self._snapshot_due(token, received_at=now):
                self._emit_snapshot(
                    token,
                    observed_at=token.changed_at,
                    received_at=now,
                )
                flushed += 1
        return flushed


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


async def _discover() -> tuple[list[str], dict[str, str], dict[str, str | None]]:
    async with GammaClient(timeout=30) as gamma:
        events = await gamma.fetch_weather_events(limit=100, max_pages=30)
    selected = _tracked_events(events)
    return _subscriptions(selected)


async def _discover_until_stopped(
    stop: asyncio.Event,
) -> tuple[list[str], dict[str, str], dict[str, str | None]] | None:
    """Run discovery, giving up when ``stop`` is set.

    Gamma discovery can take its whole HTTP timeout; SIGTERM and the
    ``--seconds`` deadline must not wait for it. ``None`` reports that the
    collector stopped before discovery finished.
    """
    discovery = asyncio.create_task(_discover())
    stopper = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({discovery, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if not discovery.done():
            return None
    finally:
        stopper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stopper
        if not discovery.done():
            discovery.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await discovery
    return discovery.result()


async def _heartbeat(websocket: Any, interval: float = PING_INTERVAL_S) -> None:
    """Send the venue's application-level heartbeat frame."""
    while True:
        await asyncio.sleep(interval)
        await websocket.send("PING")


async def _flush_periodically(
    cache: BookCache,
    stop: asyncio.Event,
    *,
    interval: float = FLUSH_INTERVAL_S,
) -> None:
    """Store pending quote and snapshot state on a timer.

    A token that stops changing sends no message, so its pending state would
    only be stored when it speaks again. A failing flush is logged and retried
    on the next tick: letting it kill the task would silently stop every timer
    flush until shutdown.
    """
    while True:
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            pass
        else:
            return
        try:
            cache.flush_pending(now=datetime.now(UTC))
        except Exception:
            LOG.exception("periodic flush failed; retrying on the next tick")


def resubscribe_frame(operation: str, token_ids: Sequence[str]) -> str:
    """Return a documented incremental subscription frame.

    The market stream accepts ``{"assets_ids": [...], "operation":
    "subscribe"}`` and ``"unsubscribe"`` frames on an open connection, so a
    periodic rediscovery never has to drop the socket.
    """
    return json.dumps({"assets_ids": list(token_ids), "operation": operation})


async def _refetch_forgotten_books(
    websocket: Any,
    cache: BookCache,
    stop: asyncio.Event,
    *,
    interval: float = REFETCH_POLL_S,
) -> None:
    """Re-subscribe every token whose book was forgotten, to get a fresh book.

    The venue never resends a book on its own, and the connection stays open for
    hours, so a token whose book a failed message dropped would stay dark until
    the next reconnect. A ``subscribe`` frame for an asset the venue already
    tracks is not a new subscription, so its answer is not guaranteed to carry a
    book: the token is unsubscribed and subscribed again, which the market
    channel answers with a fresh ``book``. ``take_refetch_tokens`` keeps a token
    that keeps failing to one re-request per interval.
    """
    while True:
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            pass
        else:
            return
        token_ids = cache.take_refetch_tokens(now=datetime.now(UTC))
        if not token_ids:
            continue
        try:
            await websocket.send(resubscribe_frame("unsubscribe", token_ids))
            await websocket.send(resubscribe_frame("subscribe", token_ids))
        except (WebSocketException, OSError):
            LOG.debug("book re-request failed; the connection is closing")
            return
        except Exception:
            # The token stays queued, so the next interval re-requests it
            # instead of leaving it dark until a reconnect.
            LOG.warning(
                "book re-request failed; retrying in %ss",
                REFETCH_INTERVAL_S,
                exc_info=True,
            )
            continue
        LOG.info("re-requested the book of %s", token_ids)


async def _rediscover_into_socket(
    websocket: Any,
    cache: BookCache,
    token_ids: list[str],
    stop: asyncio.Event,
    *,
    interval: float,
) -> None:
    """Re-run discovery on a live connection and update its subscription set.

    Only the delta is sent, so the books of tokens that stay subscribed and the
    connection itself survive the daily market roll. ``stop`` interrupts the
    wait and the discovery itself.
    """
    subscribed = set(token_ids)
    while True:
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            pass
        else:
            return
        try:
            subscriptions = await _discover_until_stopped(stop)
        except Exception:
            LOG.warning(
                "periodic rediscovery failed; keeping %s subscriptions",
                len(subscribed),
                exc_info=True,
            )
            continue
        if subscriptions is None:
            return
        _, token_by_instrument, market_by_token = subscriptions
        if not token_by_instrument:
            LOG.warning(
                "periodic rediscovery found no markets; keeping %s subscriptions",
                len(subscribed),
            )
            continue
        added, removed = cache.update_subscriptions(token_by_instrument, market_by_token)
        LOG.info(
            "rediscovered instruments=%s markets=%s added=%s removed=%s",
            len(token_by_instrument),
            len(set(market_by_token.values())),
            len(added),
            len(removed),
        )
        try:
            if added:
                await websocket.send(resubscribe_frame("subscribe", added))
            if removed:
                await websocket.send(resubscribe_frame("unsubscribe", removed))
        except (WebSocketException, OSError):
            LOG.debug("subscription update failed; the connection is closing")
            return
        subscribed = set(token_by_instrument.values())


async def _read_messages(websocket: Any, cache: BookCache) -> None:
    """Read frames until the venue closes the socket or stops sending them.

    Any inbound frame -- market data or a heartbeat ``PONG`` -- resets the idle
    timeout. A half-open socket would otherwise never deliver another message
    nor raise, so the connection is closed to let the loop reconnect.
    """
    frames = aiter(websocket)
    while True:
        try:
            async with asyncio.timeout(READ_IDLE_TIMEOUT_S):
                frame = await anext(frames)
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            raise ConnectionError(
                f"no market frame received in {READ_IDLE_TIMEOUT_S:g}s"
            ) from exc
        received_at = datetime.now(UTC)
        try:
            messages = decode_messages(frame)
        except WssTickError:
            LOG.warning("undecodable market frame: %r", frame)
            continue
        for message in messages:
            cache.handle(message, received_at=received_at)


async def _run_connection(
    url: str,
    cache: BookCache,
    token_ids: list[str],
    stop: asyncio.Event,
    *,
    rediscover_seconds: float,
) -> None:
    """Stream one connection; returns when the venue closes it."""
    async with connect(
        url,
        open_timeout=20,
        ping_interval=None,
        max_size=MAX_FRAME_BYTES,
    ) as websocket:
        await websocket.send(subscription_frame(token_ids))
        LOG.info("subscribed to %s tokens", len(token_ids))
        background = [
            asyncio.create_task(_heartbeat(websocket), name="heartbeat"),
            asyncio.create_task(
                _refetch_forgotten_books(websocket, cache, stop),
                name="book-refetch",
            ),
            asyncio.create_task(
                _rediscover_into_socket(
                    websocket,
                    cache,
                    token_ids,
                    stop,
                    interval=rediscover_seconds,
                ),
                name="rediscovery",
            ),
        ]
        try:
            await _read_messages(websocket, cache)
        finally:
            for task in background:
                task.cancel()
            results = await asyncio.gather(*background, return_exceptions=True)
            for task, result in zip(background, results, strict=True):
                # Cancelling them is the normal close path; a task that died on
                # its own is reported, so a silent heartbeat or rediscovery
                # failure does not hide behind the reconnect.
                if isinstance(result, Exception):
                    LOG.warning(
                        "background task %s failed: %r",
                        task.get_name(),
                        result,
                        exc_info=result,
                    )


async def _stream_until(
    url: str,
    cache: BookCache,
    token_ids: list[str],
    stop: asyncio.Event,
    *,
    rediscover_seconds: float = DEFAULT_REDISCOVER_MINUTES * 60.0,
) -> None:
    connection = asyncio.create_task(
        _run_connection(
            url,
            cache,
            token_ids,
            stop,
            rediscover_seconds=rediscover_seconds,
        )
    )
    stopper = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait(
            {connection, stopper},
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        stopper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stopper
    if connection not in done:
        connection.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await connection
        return
    connection.result()


async def _print_subscriptions() -> int:
    event_slugs, token_by_instrument, _ = await _discover()
    if not token_by_instrument:
        LOG.error("no active shortlisted v1/v2 markets found")
        return 1
    for instrument_id, token_id in list(token_by_instrument.items())[:10]:
        print(f"{token_id} {instrument_id}")
    print(f"event_slugs={event_slugs}")
    print(f"tokens={len(token_by_instrument)}")
    return 0


async def run(args: argparse.Namespace) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    if args.seconds > 0:
        loop.call_later(args.seconds, stop.set)

    if args.dry_run:
        return await _print_subscriptions()

    writer = TickWriter(args.dsn)
    cache = BookCache(
        writer,
        snapshot_seconds=args.snapshot_seconds,
        quote_seconds=args.quote_seconds,
    )
    flusher = asyncio.create_task(_flush_periodically(cache, stop))
    rediscover_seconds = args.rediscover_minutes * 60.0
    attempt = 0
    ever_subscribed = False
    token_by_instrument: dict[str, str] = {}
    market_by_token: dict[str, str | None] = {}
    try:
        while not stop.is_set():
            discovered = False
            try:
                subscriptions = await _discover_until_stopped(stop)
            except Exception:
                # Rediscovery is how a reconnect learns the current markets, so
                # a transient Gamma failure must not drop the subscription set:
                # keep the last known good one and try the venue anyway.
                LOG.warning(
                    "discovery failed; %s",
                    (
                        f"keeping the last known {len(token_by_instrument)} subscriptions"
                        if token_by_instrument
                        else "retrying"
                    ),
                    exc_info=True,
                )
            else:
                if subscriptions is None:
                    break
                _, token_by_instrument, market_by_token = subscriptions
                discovered = True
            if token_by_instrument:
                if discovered:
                    ever_subscribed = True
                    LOG.info(
                        "discovered instruments=%s markets=%s",
                        len(token_by_instrument),
                        len(set(market_by_token.values())),
                    )
                cache.start_connection(token_by_instrument, market_by_token)
                started = time.monotonic()
                try:
                    await _stream_until(
                        MARKET_WS_URL,
                        cache,
                        sorted(market_by_token),
                        stop,
                        rediscover_seconds=rediscover_seconds,
                    )
                    # A stop-triggered cancel of our own connection is not the
                    # venue closing the stream.
                    if not stop.is_set():
                        LOG.warning("market stream closed by the venue")
                except (WebSocketException, OSError) as exc:
                    LOG.warning("market stream failed: %s", exc)
                if time.monotonic() - started >= STABLE_CONNECTION_S:
                    attempt = 0
            elif discovered:
                LOG.error("no active shortlisted v1/v2 markets found")
                if not ever_subscribed:
                    return 1
            if stop.is_set():
                break
            delay = backoff_delay(attempt)
            attempt += 1
            LOG.info("reconnecting in %.1fs", delay)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), delay)
    finally:
        flusher.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await flusher
        except Exception:
            # The flusher survives its own flush failures; a crash here must not
            # cost the queued rows their last store.
            LOG.exception("periodic flush task failed")
        try:
            # The last observed state of a token that went quiet must not be
            # lost with the process.
            cache.flush_pending(now=datetime.now(UTC), force=True)
        finally:
            # Rows already queued must reach Postgres even if that flush failed.
            writer.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--seconds",
        type=float,
        default=0,
        help="stop after this many seconds (default: run until SIGTERM)",
    )
    parser.add_argument(
        "--snapshot-seconds",
        type=float,
        default=DEFAULT_SNAPSHOT_SECONDS,
        help=(
            "minimum seconds between two full-book snapshots of one token "
            f"(default: {DEFAULT_SNAPSHOT_SECONDS:g})"
        ),
    )
    parser.add_argument(
        "--quote-seconds",
        type=float,
        default=DEFAULT_QUOTE_SECONDS,
        help=(
            "minimum seconds between two top-of-book quotes of one token "
            f"(default: {DEFAULT_QUOTE_SECONDS:g})"
        ),
    )
    parser.add_argument(
        "--rediscover-minutes",
        type=float,
        default=DEFAULT_REDISCOVER_MINUTES,
        help=(
            "re-discover markets this often while connected, subscribing new "
            "tokens on the open socket "
            f"(default: {DEFAULT_REDISCOVER_MINUTES:g})"
        ),
    )
    parser.add_argument("--dry-run", action="store_true", help="print subscriptions and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.snapshot_seconds <= 0:
        parser.error("--snapshot-seconds must be positive")
    if args.quote_seconds <= 0:
        parser.error("--quote-seconds must be positive")
    if args.rediscover_minutes <= 0:
        parser.error("--rediscover-minutes must be positive")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
