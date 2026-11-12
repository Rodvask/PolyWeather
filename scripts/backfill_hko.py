#!/usr/bin/env python
"""Backfill HKO daily maximum/minimum labels from the Open Data API.

HKO publishes finalized daily values monthly; the current month can return
headers without rows. This is a historical backfill, not a live collector.
Only completeness ``C`` values are written, and reruns are idempotent through
``settlement_labels`` revisions.

Example:
    .venv/bin/python scripts/backfill_hko.py --start 2026-09-01 --end 2026-09-30
    .venv/bin/python scripts/backfill_hko.py --start 2026-10-01 --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

import httpx

from polyweather.data.hko import HKO_DATA_TYPES, fetch_hko_daily
from polyweather.domain.labels import SettlementLabel
from polyweather.domain.models import SettlementSource, SettlementStatistic, Unit, Venue
from polyweather.domain.stations import get_station
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
STATISTICS = {
    SettlementStatistic.HIGHEST: "CLMMAXT",
    SettlementStatistic.LOWEST: "CLMMINT",
}


def _months(start: date, end: date) -> list[tuple[int, int]]:
    months: list[tuple[int, int]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append((year, month))
        month += 1
        if month == 13:
            year += 1
            month = 1
    return months


async def _run(args: argparse.Namespace) -> int:
    station = get_station(Venue.POLYMARKET_GLOBAL, "HKO")
    if station is None:
        raise SystemExit("HKO station is not registered")
    statistics = tuple(
        SettlementStatistic(value.strip()) for value in args.statistics.split(",") if value.strip()
    )
    if not statistics:
        raise SystemExit("no statistics selected")
    if args.end < args.start:
        raise SystemExit("--end must be on or after --start")

    computed = 0
    inserted = 0
    missing = 0
    errors = 0
    by_statistic: Counter[str] = Counter()
    store = None if args.dry_run else PostgresStore(args.dsn)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            for year, month in _months(args.start, args.end):
                for statistic in statistics:
                    data_type = STATISTICS[statistic]
                    if data_type not in HKO_DATA_TYPES:
                        raise SystemExit(f"unsupported statistic: {statistic}")
                    try:
                        values = await fetch_hko_daily(
                            data_type,
                            year,
                            month,
                            client=client,
                        )
                    except Exception as exc:
                        errors += 1
                        print(f"ERROR {data_type} {year}-{month:02d}: {exc}")
                        continue
                    for target, value in sorted(values.items()):
                        if not args.start <= target <= args.end:
                            continue
                        computed += 1
                        by_statistic[data_type] += 1
                        if args.dry_run:
                            continue
                        label = SettlementLabel(
                            station_id=station.station_id,
                            date_local=target,
                            statistic=statistic,
                            source=SettlementSource.HKO,
                            input_source=f"hko_api:{data_type}",
                            value=Decimal(value),
                            unit=Unit.C,
                            bracket="",
                            report_count=1,
                            routine_report_count=1,
                            parser_version="hko-v1",
                        )
                        assert store is not None
                        if store.record_label(label):
                            inserted += 1
                    if not values:
                        missing += 1
                if store is not None:
                    try:
                        store.commit()
                    except Exception:
                        store.conn.rollback()
                        errors += 1
    finally:
        if store is not None:
            store.conn.close()

    print(
        f"SUMMARY computed={computed} inserted={inserted} "
        f"empty_months={missing} errors={errors} dry_run={args.dry_run}",
    )
    print(f"by_statistic={dict(sorted(by_statistic.items()))}")
    if computed == 0:
        print("WARNING HKO returned no complete values for the requested range")
    return 0 if errors == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1))
    parser.add_argument("--statistics", default="highest,lowest")
    parser.add_argument("--dry-run", action="store_true")
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
