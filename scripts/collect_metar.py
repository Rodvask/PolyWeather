#!/usr/bin/env python
"""Collect recent METAR/SPECI observations for the shortlist stations."""

from __future__ import annotations

import argparse
import asyncio
import os
from collections import Counter
from datetime import UTC, datetime

from polyweather.data.metar import MetarClient
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()

    stations = initial_stations()
    station_ids = [station.icao for station in stations]
    async with MetarClient(timeout=30) as metar:
        reports = await metar.fetch_reports(station_ids, hours=args.hours)

    now = datetime.now(UTC)
    latest = max((report.observed_at_utc for report in reports), default=None)
    lag_s = int((now - latest).total_seconds()) if latest is not None else None
    with PostgresStore(args.dsn) as store:
        inserted = sum(store.record_metar(report) for report in reports)
        store.record_health(
            "metar",
            last_ts=latest,
            status="ok" if reports else "degraded",
            lag_s=lag_s,
        )
        store.commit()
        counts = store.counts()

    by_station = Counter(report.station_icao for report in reports)
    print(f"reports={len(reports)} inserted={inserted} hours={args.hours}")
    print(f"by_station={dict(sorted(by_station.items()))}")
    print(f"latest={latest} lag_s={lag_s}")
    print(f"db_counts={counts}")
    return 0 if reports else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
