#!/usr/bin/env python
"""Backfill deterministic previous-run daily forecasts from Open-Meteo."""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, date, datetime, timedelta

import httpx

from polyweather.data.previous import (
    OpenMeteoPreviousClient,
    PreviousForecastError,
    valid_previous_forecasts,
)
from polyweather.domain.models import Venue
from polyweather.domain.stations import get_station, initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_MODELS = "gfs_seamless,ecmwf_ifs025,icon_seamless"


def _chunks(start: date, end: date, days: int) -> list[tuple[date, date]]:
    if end < start:
        raise ValueError("end date must be on or after start date")
    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=days - 1), end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


async def _fetch_with_retry(
    client: OpenMeteoPreviousClient,
    *,
    station: object,
    model: str,
    start: date,
    end: date,
    leads: tuple[int, ...],
):
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return await client.fetch_daily(
                station=station,
                model=model,
                start_date=start,
                end_date=end,
                leads=leads,
            )
        except httpx.HTTPStatusError as exc:
            last_error = exc
            if exc.response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                await asyncio.sleep(2 * (attempt + 1))
                continue
            raise
    assert last_error is not None
    raise last_error


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument(
        "--stations",
        default=",".join(station.icao for station in initial_stations()),
    )
    parser.add_argument("--models", default=DEFAULT_MODELS)
    parser.add_argument("--leads", default="1,2,3,4,5,6,7")
    parser.add_argument("--chunk-days", type=int, default=30)
    parser.add_argument("--delay", type=float, default=0.35)
    args = parser.parse_args()

    requested = {value.strip().upper() for value in args.stations.split(",") if value.strip()}
    stations = [
        station
        for icao in sorted(requested)
        if (station := get_station(Venue.POLYMARKET_GLOBAL, icao)) is not None
    ]
    if not stations:
        parser.error("no known stations selected")
    models = [value.strip() for value in args.models.split(",") if value.strip()]
    if not models:
        parser.error("at least one model is required")
    try:
        leads = tuple(int(value) for value in args.leads.split(",") if value.strip())
    except ValueError:
        parser.error("leads must be comma-separated integers")
    if not leads or any(lead < 1 or lead > 7 for lead in leads):
        parser.error("leads must be between 1 and 7")
    try:
        chunks = _chunks(args.start, args.end, args.chunk_days)
    except ValueError as exc:
        parser.error(str(exc))

    requests = 0
    inserted = 0
    records = 0
    errors = 0
    latest: date | None = None
    by_model: dict[str, int] = {model: 0 for model in models}

    with PostgresStore(args.dsn) as store:
        async with OpenMeteoPreviousClient() as client:
            for station in stations:
                for model in models:
                    for chunk_start, chunk_end in chunks:
                        requests += 1
                        # One-day margin on both sides so local-day buckets are complete.
                        request_start = chunk_start - timedelta(days=1)
                        request_end = chunk_end + timedelta(days=1)
                        try:
                            fetched = await _fetch_with_retry(
                                client,
                                station=station,
                                model=model,
                                start=request_start,
                                end=request_end,
                                leads=leads,
                            )
                        except (httpx.HTTPStatusError, PreviousForecastError) as exc:
                            errors += 1
                            print(
                                f"station={station.icao} model={model} "
                                f"{chunk_start}..{chunk_end} error={exc}",
                            )
                            continue
                        selected = [
                            record
                            for record in fetched
                            if chunk_start <= record.date_local <= chunk_end
                        ]
                        selected = list(valid_previous_forecasts(selected, as_of=date.today()))
                        records += len(selected)
                        inserted += store.record_previous_daily(selected)
                        store.commit()
                        if selected:
                            chunk_latest = max(record.date_local for record in selected)
                            if latest is None or chunk_latest > latest:
                                latest = chunk_latest
                        by_model[model] += len(selected)
                        print(
                            f"station={station.icao} model={model} "
                            f"{chunk_start}..{chunk_end} records={len(selected)}",
                        )
                        if args.delay:
                            await asyncio.sleep(args.delay)

        store.record_health(
            "previous_daily",
            last_ts=(
                datetime.combine(latest, datetime.min.time(), tzinfo=UTC)
                if latest is not None
                else None
            ),
            status="ok" if records and not errors else "degraded",
            lag_s=None,
        )
        store.commit()
        counts = store.counts()

    print(
        f"SUMMARY requests={requests} records={records} inserted={inserted} errors={errors}",
    )
    print(f"by_model={dict(sorted(by_model.items()))}")
    print(f"latest={latest}")
    print(f"db_counts={counts}")
    return 0 if records and not errors else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
