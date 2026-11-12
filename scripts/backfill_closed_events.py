#!/usr/bin/env python
"""Backfill closed weather events and their CLOB price history.

Gamma keeps resolved weather events addressable by canonical slug, but older
events use slug variants (for example ``jan-22``, ``jan-23-25`` or
``new-york-city``). ``--discover`` walks the closed ``weather`` listing and
filters daily temperature titles. The slug day is the target; ``endDate``
provides the missing/stale year and is only the fallback when the slug is
unparseable. For each closed event in a date range this script persists the event/market
snapshots and fetches yes-token price history around the target local day. It
is idempotent: event snapshots deduplicate by metadata hash and price points
by ``(token_id, observed_at)``.

Example:
    .venv/bin/python scripts/backfill_closed_events.py \
        --discover --start 2025-01-01 --end 2025-12-31
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from datetime import UTC, date, datetime, time, timedelta

from polyweather.data.clob import ClobClient, PricePoint
from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.domain.slugs import (
    WeatherKind,
    parse_weather_event_slug,
    weather_event_slug,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST = ("los-angeles", "houston", "denver", "seattle", "miami")
KINDS: tuple[WeatherKind, ...] = ("highest", "lowest")
DAILY_TITLE_RE = re.compile(
    r"^(highest|lowest)\s+temperature\s+in\s+.+\s+on\s+.+$",
    re.IGNORECASE,
)


def _event_end_date(event: GammaEvent) -> date | None:
    raw = event.raw.get("endDate")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC).date()
    except ValueError:
        return None


def _event_target_date(event: GammaEvent) -> date | None:
    """Target day from the slug, using endDate only as a year/fallback ref.

    A market can close at midnight UTC (previous station-local day) or after
    the local day (23:55Z / next-day 12:00Z). The slug day is the target; using
    the UTC date of ``endDate`` would shift May-12 NYC to May-13.
    """
    end_date = _event_end_date(event)
    ref = parse_weather_event_slug(event.slug, reference_date=end_date)
    return ref.date if ref is not None else end_date


def _event_kind(event: GammaEvent) -> WeatherKind | None:
    text = f"{event.title or ''} {event.slug or ''}".lower()
    if "lowest temperature" in text:
        return "lowest"
    if "highest temperature" in text:
        return "highest"
    return None


def _is_discovered_in_scope(
    event: GammaEvent,
    *,
    start: date,
    end: date,
    kinds: set[WeatherKind],
) -> bool:
    target = _event_target_date(event)
    kind = _event_kind(event)
    return (
        event.closed
        and target is not None
        and start <= target <= end
        and kind in kinds
        and DAILY_TITLE_RE.match(event.title or "") is not None
    )


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date: {value}") from exc


def _date_range(start: date, end: date) -> tuple[date, ...]:
    if end < start:
        raise ValueError("end must be on or after start")
    days = (end - start).days + 1
    return tuple(start + timedelta(days=offset) for offset in range(days))


def _slugs(
    cities: tuple[str, ...],
    dates: tuple[date, ...],
    kinds: tuple[WeatherKind, ...],
) -> tuple[str, ...]:
    slugs = [
        weather_event_slug(kind, city, target_date, version=version)
        for version in ("v1", "v2")
        for city in cities
        for target_date in dates
        for kind in kinds
    ]
    return tuple(dict.fromkeys(slugs))


def _price_window(target_date: date) -> tuple[int, int]:
    """Return a UTC window covering the target day and its settlement lag."""
    start = datetime.combine(target_date - timedelta(days=2), time.min, tzinfo=UTC)
    end = datetime.combine(target_date + timedelta(days=2), time.min, tzinfo=UTC)
    return int(start.timestamp()), int(end.timestamp())


def _is_closed_in_scope(
    event: GammaEvent,
    *,
    start: date,
    end: date,
    cities: set[str],
    kinds: set[WeatherKind],
) -> bool:
    ref = parse_weather_event_slug(event.slug)
    return (
        event.closed
        and ref is not None
        and start <= ref.date <= end
        and ref.city_slug in cities
        and ref.kind in kinds
    )


async def _fetch_event(
    gamma: GammaClient,
    semaphore: asyncio.Semaphore,
    slug: str,
) -> GammaEvent | None:
    async with semaphore:
        for attempt in range(3):
            try:
                return await gamma.fetch_event_by_slug(slug)
            except Exception as exc:  # noqa: BLE001 - network retries
                if attempt == 2:
                    print(f"event failed slug={slug}: {exc}", file=sys.stderr)
                    return None
                await asyncio.sleep(0.5 * (attempt + 1))
    return None


async def _fetch_prices(
    clob: ClobClient,
    semaphore: asyncio.Semaphore,
    token_id: str,
    *,
    start_ts: int,
    end_ts: int,
    fidelity: int,
) -> tuple[tuple[PricePoint, ...], int]:
    """Fetch history, retrying once at coarser fidelity on a 400/rate error."""
    async with semaphore:
        last_error: Exception | None = None
        for attempt in range(3):
            for candidate in dict.fromkeys((fidelity, 60)):
                try:
                    points = await clob.get_price_history(
                        token_id,
                        fidelity=candidate,
                        start_ts=start_ts,
                        end_ts=end_ts,
                    )
                    return points, candidate
                except Exception as exc:  # noqa: BLE001 - network retries
                    last_error = exc
                    if candidate != 60:
                        continue
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (attempt + 1))
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"price history failed for {token_id}")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_parse_date, required=True)
    parser.add_argument("--end", type=_parse_date, required=True)
    parser.add_argument(
        "--cities",
        default=",".join(SHORTLIST),
        help=f"comma-separated city slugs (default: {','.join(SHORTLIST)})",
    )
    parser.add_argument(
        "--kinds",
        default="highest",
        help="comma-separated highest/lowest (default: highest)",
    )
    parser.add_argument("--fidelity", type=int, default=15)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument(
        "--discover",
        action="store_true",
        help=(
            "discover closed events from the weather listing instead of probing "
            "canonical slugs; handles legacy slugs. The listing may omit some "
            "events. --cities is ignored"
        ),
    )
    parser.add_argument("--max-pages", type=int, default=200)
    args = parser.parse_args()

    cities = tuple(city.strip() for city in args.cities.split(",") if city.strip())
    kinds = tuple(kind.strip() for kind in args.kinds.split(",") if kind.strip())
    invalid_kinds = [kind for kind in kinds if kind not in KINDS]
    if invalid_kinds:
        parser.error(f"invalid kinds: {invalid_kinds}; expected {KINDS}")
    if not cities:
        parser.error("at least one city is required")
    if args.fidelity < 1:
        parser.error("--fidelity must be positive")
    if args.max_pages < 1:
        parser.error("--max-pages must be positive")

    try:
        dates = _date_range(args.start, args.end)
    except ValueError as exc:
        parser.error(str(exc))

    async with GammaClient(timeout=30) as gamma:
        if args.discover:
            raw_events = await gamma.fetch_all_events(
                tag_slug="weather",
                active=None,
                closed=True,
                page_size=100,
                max_pages=args.max_pages,
                # The listing filters on event start, which can be several
                # days before the target local day. Use a week of slack so a
                # range starting on the target date does not drop it.
                start_date_min=args.start - timedelta(days=7),
                start_date_max=args.end + timedelta(days=1),
            )
            events = tuple(
                event
                for event in raw_events
                if _is_discovered_in_scope(
                    event,
                    start=args.start,
                    end=args.end,
                    kinds=set(kinds),  # type: ignore[arg-type]
                )
            )
            lookup = f"listing_pages_max={args.max_pages}"
        else:
            slugs = _slugs(cities, dates, kinds)  # type: ignore[arg-type]
            semaphore = asyncio.Semaphore(args.concurrency)
            raw_events = await asyncio.gather(
                *(_fetch_event(gamma, semaphore, slug) for slug in slugs),
            )
            events = tuple(
                event
                for event in raw_events
                if event is not None
                and _is_closed_in_scope(
                    event,
                    start=args.start,
                    end=args.end,
                    cities=set(cities),
                    kinds=set(kinds),  # type: ignore[arg-type]
                )
            )
            lookup = f"slugs={len(slugs)}"
    if not events:
        print(f"no closed events {lookup}")
        return 1

    observed_at = datetime.now(UTC)
    with PostgresStore(args.dsn) as store:
        market_count = 0
        for event in events:
            snapshot_id = store.record_event(event, observed_at)
            for market in event.markets:
                store.record_market(snapshot_id, market)
                market_count += 1
        store.commit()
        event_count = len({event.event_id or event.slug for event in events})
        print(f"{lookup} events={event_count} markets={market_count}")

    requests: list[tuple[str, str, int, int]] = []
    seen_tokens: set[str] = set()
    for event in events:
        target = _event_target_date(event)
        if target is None:
            continue
        start_ts, end_ts = _price_window(target)
        for market in event.markets:
            token_id = market.yes_token
            if token_id is None or not market.market_id:
                continue
            if token_id in seen_tokens:
                continue
            seen_tokens.add(token_id)
            requests.append((market.market_id, token_id, start_ts, end_ts))

    async with ClobClient(timeout=30) as clob:
        semaphore = asyncio.Semaphore(args.concurrency)
        results = await asyncio.gather(
            *(
                _fetch_prices(
                    clob,
                    semaphore,
                    token_id,
                    start_ts=start_ts,
                    end_ts=end_ts,
                    fidelity=args.fidelity,
                )
                for _, token_id, start_ts, end_ts in requests
            ),
            return_exceptions=True,
        )

    inserted = 0
    point_count = 0
    failures = 0
    last_ts: datetime | None = None
    with PostgresStore(args.dsn) as store:
        for (market_id, token_id, _, _), result in zip(requests, results, strict=True):
            if isinstance(result, BaseException):
                failures += 1
                print(f"price failed token={token_id}: {result}", file=sys.stderr)
                continue
            points, used_fidelity = result
            inserted += store.record_prices(
                token_id,
                market_id,
                points,
                fidelity_min=used_fidelity,
            )
            point_count += len(points)
            if points:
                point_ts = datetime.fromtimestamp(points[-1].timestamp, tz=UTC)
                if last_ts is None or point_ts > last_ts:
                    last_ts = point_ts
        # Historical backfill: no data_health row. lag_s on the newest
        # historical point is not live freshness, and a failed run must not
        # create a permanent unknown-source warning.
        store.commit()
        counts = store.counts()

    print(
        f"price_requests={len(requests)} points={point_count} inserted={inserted} "
        f"failures={failures} last_ts={last_ts}",
    )
    print(f"db_counts={counts}")
    return 0 if requests and not failures else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
