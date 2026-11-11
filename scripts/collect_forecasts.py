#!/usr/bin/env python
"""Collect Open-Meteo ensemble forecasts for the shortlist stations.

Open-Meteo does not expose the ensemble cycle in this endpoint, so ``run_time``
is stored as NULL and ``fetched_at`` is the conservative point-in-time vintage.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from polyweather.data.forecasts import OpenMeteoEnsembleClient
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_MODELS = "gfs_seamless,ecmwf_ifs025"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--models", default=DEFAULT_MODELS)
    parser.add_argument("--forecast-days", type=int, default=3)
    args = parser.parse_args()

    stations = [station for station in initial_stations() if station.latitude is not None]
    models = [model.strip() for model in args.models.split(",") if model.strip()]
    runs = []
    failures = 0
    async with OpenMeteoEnsembleClient(timeout=30) as forecasts:
        for station in stations:
            for model in models:
                try:
                    run = await forecasts.fetch(
                        station_id=station.station_id,
                        latitude=station.latitude,
                        longitude=station.longitude,
                        model=model,
                        forecast_days=args.forecast_days,
                    )
                except Exception as exc:
                    failures += 1
                    print(
                        f"forecast failed station={station.station_id} model={model}: {exc}",
                        file=sys.stderr,
                    )
                    continue
                runs.append(run)

    with PostgresStore(args.dsn) as store:
        for run in runs:
            store.record_forecast(run)
        last_ts = max((run.fetched_at for run in runs), default=None)
        store.record_health(
            "forecasts",
            last_ts=last_ts,
            status="ok" if runs and not failures else "degraded",
            lag_s=0 if last_ts is not None else None,
        )
        store.commit()
        counts = store.counts()

    print(f"runs={len(runs)} failures={failures} models={models}")
    print(f"values={sum(len(run.values) for run in runs)}")
    print(f"db_counts={counts}")
    return 0 if runs else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
