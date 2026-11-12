#!/usr/bin/env python
"""Collect rolling previous-run daily forecasts for the next week."""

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
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_MODELS = "gfs_seamless,ecmwf_ifs025,icon_seamless,ncep_nbm_conus"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--days-ahead", type=int, default=7)
    parser.add_argument("--models", default=DEFAULT_MODELS)
    parser.add_argument(
        "--stations",
        default=",".join(station.icao for station in initial_stations()),
    )
    args = parser.parse_args()

    requested = {value.strip().upper() for value in args.stations.split(",") if value.strip()}
    stations = [station for station in initial_stations() if station.icao in requested]
    if not stations:
        parser.error("no known stations selected")
    models = [value.strip() for value in args.models.split(",") if value.strip()]
    if not models:
        parser.error("at least one model is required")
    if args.days_ahead < 0 or args.days_ahead > 10:
        parser.error("days-ahead must be between 0 and 10")

    today = date.today()
    end = today + timedelta(days=args.days_ahead)
    inserted = 0
    records = 0
    errors = 0
    latest: date | None = None

    with PostgresStore(args.dsn) as store:
        async with OpenMeteoPreviousClient() as client:
            for station in stations:
                for model in models:
                    try:
                        fetched = await client.fetch_daily(
                            station=station,
                            model=model,
                            start_date=today,
                            end_date=end,
                            leads=(1, 2, 3, 4, 5, 6, 7),
                        )
                    except (httpx.HTTPStatusError, PreviousForecastError) as exc:
                        errors += 1
                        print(f"station={station.icao} model={model} error={exc}")
                        continue
                    # Drop leads whose N-days-earlier run does not exist yet;
                    # the API otherwise echoes the current forecast.
                    fetched = valid_previous_forecasts(fetched, as_of=today)
                    records += len(fetched)
                    inserted += store.record_previous_daily(fetched)
                    store.commit()
                    for record in fetched:
                        if latest is None or record.date_local > latest:
                            latest = record.date_local
                    print(
                        f"station={station.icao} model={model} records={len(fetched)}",
                    )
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
        f"SUMMARY window={today}..{end} records={records} inserted={inserted} errors={errors}",
    )
    print(f"db_counts={counts}")
    return 0 if records and not errors else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
