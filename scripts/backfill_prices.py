#!/usr/bin/env python
"""Backfill CLOB price history for the shortlist's highest-temperature markets."""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime

from polyweather.data.clob import ClobClient, PricePoint
from polyweather.data.gamma import GammaClient, GammaEvent
from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST = {"los-angeles", "houston", "denver", "seattle", "miami"}


def _event_start(event: GammaEvent, fallback: int) -> int:
    raw = event.raw.get("startDate")
    if not isinstance(raw, str):
        return fallback
    try:
        return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return fallback


def _shortlist_events(events: tuple[GammaEvent, ...]) -> tuple[GammaEvent, ...]:
    today = datetime.now(UTC).date()
    selected = []
    for event in events:
        ref = parse_weather_event_slug(event.slug)
        if ref is None or ref.kind != "highest" or ref.city_slug not in SHORTLIST:
            continue
        if ref.date >= today:
            selected.append(event)
    return tuple(selected)


async def _fetch_one(
    clob: ClobClient,
    semaphore: asyncio.Semaphore,
    market_id: str,
    token_id: str,
    start_ts: int,
    end_ts: int,
    fidelity: int,
) -> tuple[str, str, tuple[PricePoint, ...]]:
    async with semaphore:
        points = await clob.get_price_history(
            token_id,
            fidelity=fidelity,
            start_ts=start_ts,
            end_ts=end_ts,
        )
        return market_id, token_id, points


def _price_health_status(*, has_data: bool, failures: int) -> str:
    """Return ``ok`` only when at least one price point was observed cleanly."""
    return "ok" if has_data and failures == 0 else "degraded"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--lookback-days", type=int, default=7)
    args = parser.parse_args()

    async with GammaClient(timeout=30) as gamma:
        events = await gamma.fetch_weather_events(limit=100, max_pages=30)
    events = _shortlist_events(events)
    if not events:
        print("no shortlist events returned")
        return 1

    now = int(datetime.now(UTC).timestamp())
    fallback_start = now - args.lookback_days * 86400
    requests: list[tuple[str, str, int, int, int]] = []
    for event in events:
        start_ts = max(fallback_start, _event_start(event, fallback_start))
        age_days = max(0, (now - start_ts) / 86400)
        fidelity = 1 if age_days <= 7 else 5 if age_days <= 60 else 30 if age_days <= 90 else 180
        for market in event.markets:
            token_id = market.yes_token
            if token_id is None:
                continue
            requests.append((market.market_id, token_id, start_ts, now, fidelity))

    async with ClobClient(timeout=30) as clob:
        semaphore = asyncio.Semaphore(args.concurrency)
        results = await asyncio.gather(
            *(
                _fetch_one(clob, semaphore, market_id, token_id, start_ts, end_ts, fidelity)
                for market_id, token_id, start_ts, end_ts, fidelity in requests
            ),
            return_exceptions=True,
        )

    rows: list[tuple[str, str, tuple[PricePoint, ...], int]] = []
    failures = 0
    last_ts: datetime | None = None
    for request, result in zip(requests, results, strict=True):
        if isinstance(result, BaseException):
            failures += 1
            continue
        market_id, token_id, points = result
        fidelity = request[4]
        rows.append((market_id, token_id, points, fidelity))
        if points:
            point_ts = datetime.fromtimestamp(points[-1].timestamp, tz=UTC)
            last_ts = point_ts if last_ts is None or point_ts > last_ts else last_ts

    with PostgresStore(args.dsn) as store:
        total_points = sum(
            store.record_prices(token_id, market_id, points, fidelity_min=fidelity)
            for market_id, token_id, points, fidelity in rows
        )
        lag_s = int((datetime.now(UTC) - last_ts).total_seconds()) if last_ts else None
        has_data = last_ts is not None
        store.record_health(
            "prices",
            last_ts=last_ts,
            status=_price_health_status(has_data=has_data, failures=failures),
            lag_s=lag_s,
        )
        store.commit()
        counts = store.counts()

    print(f"events={len(events)} markets={len(requests)} failures={failures}")
    print(f"rows={total_points} points={sum(len(points) for _, _, points, _ in rows)}")
    print(f"last_ts={last_ts} lag_s={lag_s}")
    print(f"db_counts={counts}")
    return 0 if has_data else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
