#!/usr/bin/env python
"""Backfill historical METAR/SPECI observations from the IEM ASOS archive.

The collector is chunked by UTC month so a failed request does not discard the
whole run. IEM throttles requests to roughly one per second per IP; the default
delay respects that limit.

Example:
    python scripts/backfill_iem.py --start 2024-01-01 --end 2026-11-09
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta

from polyweather.data.iem import IemAsosClient
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _recent_bounds(today: date, recent_days: int) -> tuple[date, date]:
    """Return the IEM fetch window covering ``recent_days`` label days.

    ``--end`` is inclusive and the client reads through the next UTC
    midnight, so ending at ``today`` covers the local-day tail of yesterday.
    """
    return today - timedelta(days=recent_days), today


def _month_start(value: date, offset: int) -> date:
    month = value.month + offset
    year = value.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    return date(year, month, 1)


def _chunks(start: date, end: date) -> list[tuple[datetime, datetime]]:
    if end < start:
        raise ValueError("end date must be on or after start date")
    chunks: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor <= end:
        boundary = _month_start(cursor, 1)
        chunk_end = min(boundary, end + timedelta(days=1))
        chunks.append(
            (
                datetime.combine(cursor, time.min, tzinfo=UTC),
                datetime.combine(chunk_end, time.min, tzinfo=UTC),
            )
        )
        cursor = chunk_end
    return chunks


def _parse_station_ids(raw: str) -> list[str]:
    return [value.strip().upper() for value in raw.split(",") if value.strip()]


async def main() -> int:
    today_utc = datetime.now(UTC).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=today_utc)
    parser.add_argument(
        "--recent-days",
        type=int,
        default=0,
        help="backfill N days ending today UTC; covers local-day tails",
    )
    parser.add_argument(
        "--stations",
        default=",".join(station.icao for station in initial_stations()),
    )
    parser.add_argument("--report-types", default="3,4")
    parser.add_argument("--delay", type=float, default=1.1)
    args = parser.parse_args()
    if args.recent_days:
        if args.recent_days < 1:
            parser.error("--recent-days must be positive")
        # Fetch through the current UTC day: a US local settlement day ends
        # up to 08:00 UTC on the following date, so ending at
        # ``today - 1`` would leave the last 8 hours empty.
        args.start, args.end = _recent_bounds(today_utc, args.recent_days)

    station_ids = _parse_station_ids(args.stations)
    if not station_ids:
        parser.error("--stations cannot be empty")
    report_types = tuple(int(value) for value in args.report_types.split(",") if value.strip())
    try:
        chunks = _chunks(args.start, args.end)
    except ValueError as exc:
        parser.error(str(exc))

    reports = 0
    inserted = 0
    failures = 0
    by_station: Counter[str] = Counter()
    latest: datetime | None = None

    with PostgresStore(args.dsn) as store:
        async with IemAsosClient() as iem:
            for index, (chunk_start, chunk_end) in enumerate(chunks, start=1):
                try:
                    batch = await iem.fetch_metars(
                        station_ids,
                        start=chunk_start,
                        end=chunk_end,
                        report_types=report_types,
                    )
                except Exception as exc:
                    failures += 1
                    print(
                        f"FAIL chunk={index}/{len(chunks)} "
                        f"{chunk_start.date()}..{chunk_end.date()} "
                        f"{type(exc).__name__}: {exc}",
                    )
                    if index < len(chunks):
                        await asyncio.sleep(args.delay)
                    continue

                batch_inserted = 0
                for report in batch:
                    if store.record_metar(report):
                        batch_inserted += 1
                    by_station[report.station_icao] += 1
                    if latest is None or report.observed_at_utc > latest:
                        latest = report.observed_at_utc
                store.commit()
                reports += len(batch)
                inserted += batch_inserted
                print(
                    f"chunk={index}/{len(chunks)} {chunk_start.date()}..{chunk_end.date()} "
                    f"reports={len(batch)} inserted={batch_inserted}",
                )
                if index < len(chunks):
                    await asyncio.sleep(args.delay)

        store.record_health(
            "metar_iem",
            last_ts=latest,
            status="ok" if reports and not failures else "degraded",
            lag_s=None,
        )
        store.commit()
        counts = store.counts()

    print(
        f"SUMMARY chunks={len(chunks)} reports={reports} inserted={inserted} failures={failures}",
    )
    print(f"by_station={dict(sorted(by_station.items()))}")
    print(f"latest={latest}")
    print(f"db_counts={counts}")
    return 0 if reports and not failures else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
