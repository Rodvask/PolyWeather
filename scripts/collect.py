#!/usr/bin/env python
"""Collect a point-in-time Gamma catalog and shortlist CLOB books.

Example:
    docker compose --env-file .env -f docker/compose.yaml up -d
    .venv/bin/python scripts/collect.py
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections import defaultdict
from datetime import UTC, date, datetime

from polyweather.data.clob import ClobClient, OrderBook
from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST = {"los-angeles", "houston", "denver", "seattle", "miami"}


def _current_events(events: tuple[GammaEvent, ...]) -> tuple[GammaEvent, ...]:
    today = datetime.now(UTC).date()
    return tuple(
        event
        for event in events
        if (ref := parse_weather_event_slug(event.slug)) is not None and ref.date >= today
    )


def _version_rank(event: GammaEvent) -> int:
    ref = parse_weather_event_slug(event.slug)
    return 0 if ref is not None and ref.version == "v2" else 1


def _select_events(
    events: tuple[GammaEvent, ...],
    *,
    target_date: date | None,
    kinds: set[str],
) -> dict[tuple[str, str], list[GammaEvent]]:
    """Select events for the nearest date, keeping both protocol versions.

    A city/kind can have a v1 and a v2 event on the same date during the
    migration. Both have distinct outcome tokens and books, so book collection
    must not collapse them to one.
    """
    today = datetime.now(UTC).date()
    candidates: dict[tuple[str, str], list[GammaEvent]] = defaultdict(list)
    for event in events:
        ref = parse_weather_event_slug(event.slug)
        if ref is None or ref.kind not in kinds or ref.city_slug not in SHORTLIST:
            continue
        if target_date is not None:
            if ref.date != target_date:
                continue
        elif ref.date < today:
            continue
        candidates[(ref.city_slug, ref.kind)].append(event)

    selected: dict[tuple[str, str], list[GammaEvent]] = {}
    for key, rows in candidates.items():
        if target_date is None:
            nearest = min(parse_weather_event_slug(event.slug).date for event in rows)
            rows = [
                event
                for event in rows
                if parse_weather_event_slug(event.slug).date == nearest
            ]
        selected[key] = sorted(
            rows,
            key=lambda event: (
                _version_rank(event),
                event.event_id or event.slug or "",
            ),
        )
    return selected


async def _fetch_books(
    events: dict[tuple[str, str], list[GammaEvent]],
) -> tuple[list[tuple[str, datetime, OrderBook]], int]:
    rows: list[tuple[str, datetime, OrderBook]] = []
    failures = 0
    async with ClobClient() as clob:
        for event_rows in events.values():
            for event in event_rows:
                for market in event.markets:
                    # ``endDate`` is not a trading cutoff: daily highest/lowest
                    # markets share 12:00 UTC and may remain open afterwards.
                    token_id = market.yes_token
                    if token_id is None:
                        continue
                    try:
                        book = await clob.get_book(token_id)
                    except Exception:
                        failures += 1
                        continue
                    rows.append((market.market_id, datetime.now(UTC), book))
    return rows, failures


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--all-active", action="store_true")
    parser.add_argument("--no-books", action="store_true")
    parser.add_argument(
        "--target-date",
        type=date.fromisoformat,
        default=None,
        help="fetch books only for this local event date (default: nearest highest)",
    )
    parser.add_argument(
        "--kind",
        choices=("highest", "lowest", "both"),
        default=None,
        help="book event kind; defaults to both with --target-date, otherwise highest",
    )
    args = parser.parse_args()
    if (args.target_date is not None and args.kind is None) or args.kind == "both":
        kinds = {"highest", "lowest"}
    elif args.kind is None:
        kinds = {"highest"}
    else:
        kinds = {args.kind}

    async with GammaClient(timeout=30) as gamma:
        events = await gamma.fetch_weather_events(limit=100, max_pages=30)
    if not args.all_active:
        events = _current_events(events)
    if not events:
        print("no events returned")
        return 1

    book_rows: list[tuple[str, datetime, OrderBook]] = []
    book_failures = 0
    if not args.no_books:
        book_events = _select_events(
            events,
            target_date=args.target_date,
            kinds=kinds,
        )
        book_rows, book_failures = await _fetch_books(book_events)
    observed_at = datetime.now(UTC)

    with PostgresStore(args.dsn) as store:
        market_count = 0
        for event in events:
            snapshot_id = store.record_event(event, observed_at)
            for market in event.markets:
                store.record_market(snapshot_id, market)
                market_count += 1
        for market_id, ts, book in book_rows:
            store.record_book(market_id, ts, book)
        store.record_health("gamma", last_ts=observed_at, status="ok", lag_s=0)
        if not args.no_books:
            latest_book_ts = max((ts for _, ts, _ in book_rows), default=None)
            lag_s = (
                int((observed_at - latest_book_ts).total_seconds())
                if latest_book_ts is not None
                else None
            )
            store.record_health(
                "clob",
                last_ts=latest_book_ts,
                status="ok" if book_rows else "degraded",
                lag_s=lag_s,
            )
        store.commit()
        counts = store.counts()
        latest = store.latest_books(limit=5)

    print(f"events={len(events)} markets={market_count} books={len(book_rows)}")
    print(f"book_failures={book_failures}")
    print(f"db_counts={counts}")
    for row in latest:
        print(f"latest_book={row}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
