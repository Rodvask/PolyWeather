#!/usr/bin/env python
"""Build daily settlement labels from archived IEM METAR observations."""

from __future__ import annotations

import argparse
import os
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from polyweather.domain.labels import label_from_reports
from polyweather.domain.models import (
    MetarObservation,
    ReportType,
    SettlementStatistic,
    Venue,
)
from polyweather.domain.settlement import day_bounds_utc
from polyweather.domain.stations import get_station, initial_stations
from polyweather.storage.postgres import PostgresStore

COMPLETENESS_MARGIN = timedelta(hours=1)

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _expected_latest(now: datetime) -> date:
    """Latest settlement date that should exist after the local-day tail.

    US local days end at 08:00 UTC; allow one hour before requiring the
    previous local date.
    """
    lag = 1 if now.hour >= 9 else 2
    return now.date() - timedelta(days=lag)


def _day_is_covered(
    observations: list[MetarObservation],
    start: datetime,
    end: datetime,
) -> bool:
    """Require routine temperatures near both edges of the local day."""
    times = [
        observation.observed_at_utc
        for observation in observations
        if observation.observed_at_utc is not None
        and observation.report_type is not ReportType.SPECI
        and observation.temp_c is not None
    ]
    if not times:
        return False
    return (
        min(times) <= start + COMPLETENESS_MARGIN
        and max(times) >= end - COMPLETENESS_MARGIN
    )


def _dates(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("end date must be on or after start date")
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _parse_station_ids(raw: str) -> list[str]:
    return [value.strip().upper() for value in raw.split(",") if value.strip()]


def main() -> int:
    now = datetime.now(UTC)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=now.date() - timedelta(days=1),
    )
    parser.add_argument(
        "--recent-days",
        type=int,
        default=0,
        help="backfill the last N complete UTC dates instead of --start/--end",
    )
    parser.add_argument(
        "--stations",
        default=",".join(station.icao for station in initial_stations()),
    )
    parser.add_argument("--statistics", default="highest,lowest")
    parser.add_argument("--source", default="iem_asos")
    args = parser.parse_args()
    if args.recent_days:
        if args.recent_days < 1:
            parser.error("--recent-days must be positive")
        args.end = now.date() - timedelta(days=1)
        args.start = args.end - timedelta(days=args.recent_days - 1)

    requested = set(_parse_station_ids(args.stations))
    stations = [
        station
        for icao in sorted(requested)
        if (station := get_station(Venue.POLYMARKET_GLOBAL, icao)) is not None
    ]
    if not stations:
        parser.error("no known stations selected")
    statistics = tuple(
        SettlementStatistic(value.strip()) for value in args.statistics.split(",") if value.strip()
    )
    try:
        dates = _dates(args.start, args.end)
    except ValueError as exc:
        parser.error(str(exc))

    computed = 0
    inserted = 0
    missing = 0
    incomplete = 0
    errors = 0
    latest: date | None = None
    by_station: Counter[str] = Counter()

    with PostgresStore(args.dsn) as store:
        for station in stations:
            station_computed = 0
            for target_date in dates:
                start, end = day_bounds_utc(target_date, station.timezone)
                if end > now:
                    incomplete += 1
                    continue
                observations = store.metar_observations(
                    station.icao,
                    start=start,
                    end=end,
                    source=args.source,
                )
                if not observations or not _day_is_covered(observations, start, end):
                    incomplete += 1
                    missing += len(statistics)
                    continue
                for statistic in statistics:
                    try:
                        label = label_from_reports(
                            station,
                            target_date,
                            statistic,
                            observations,
                            input_source=args.source,
                        )
                    except ValueError:
                        missing += 1
                        continue
                    computed += 1
                    station_computed += 1
                    by_station[station.icao] += 1
                    if store.record_label(label):
                        inserted += 1
                    if latest is None or target_date > latest:
                        latest = target_date
                try:
                    store.commit()
                except Exception:
                    store.conn.rollback()
                    errors += 1
            print(f"station={station.icao} labels={station_computed}")

        status = "ok" if computed and not errors and not missing else "degraded"
        if status == "ok" and (latest is None or latest < _expected_latest(now)):
            status = "degraded"
        previous = store.conn.execute(
            "SELECT last_ts FROM data_health WHERE source = 'labels_iem'",
        ).fetchone()
        store.record_health(
            "labels_iem",
            last_ts=now if status == "ok" else (previous[0] if previous else None),
            status=status,
            lag_s=None,
        )
        store.commit()
        counts = store.counts()

    print(
        f"SUMMARY dates={len(dates)} computed={computed} inserted={inserted} "
        f"missing={missing} incomplete={incomplete} errors={errors}",
    )
    print(f"by_station={dict(sorted(by_station.items()))}")
    print(f"latest={latest}")
    print(f"db_counts={counts}")
    return 0 if computed and not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
