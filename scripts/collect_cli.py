#!/usr/bin/env python
"""Collect official NWS Daily Climate Report (CLI) settlement labels.

The CLI is the settlement source for US temperature contracts. Only final
reports (``YESTERDAY`` section) are persisted; evening preliminary reports
(``TODAY``) are skipped. Labels are recorded under ``source=nws_cli`` and
``input_source=nws_api:<product_id>`` so a later correction creates a new,
higher-``label_id`` row instead of colliding with the initial report.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, date, datetime

from polyweather.data.nws_cli import NWS_CLI_LOCATIONS, CliProduct, NwsCliClient
from polyweather.domain.labels import SettlementLabel
from polyweather.domain.models import SettlementSource, SettlementStatistic, Unit, Venue
from polyweather.domain.stations import StationSpec, all_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_STATIONS = "KNYC,KMDW,KSFO,KMIA,KLAX"
PARSER_VERSION = "cli-v1"


def _parse_stations(raw: str) -> tuple[str, ...]:
    icaos = tuple(value.strip().upper() for value in raw.split(",") if value.strip())
    unknown = [icao for icao in icaos if icao not in NWS_CLI_LOCATIONS]
    if unknown:
        raise SystemExit(f"no CLI location mapping for: {', '.join(unknown)}")
    missing = [icao for icao in icaos if not _stations_for_icao(icao)]
    if missing:
        raise SystemExit(f"no active Polymarket US station for: {', '.join(missing)}")
    return icaos


def _stations_for_icao(icao: str) -> tuple[StationSpec, ...]:
    return tuple(
        station
        for station in all_stations()
        if station.active
        and station.venue is Venue.POLYMARKET_US
        and station.source is SettlementSource.NWS_CLI
        and station.icao == icao
        and station.unit is Unit.F
    )


def _labels(product: CliProduct, station: StationSpec) -> tuple[SettlementLabel, ...]:
    values = (
        (SettlementStatistic.HIGHEST, product.high_f),
        (SettlementStatistic.LOWEST, product.low_f),
    )
    return tuple(
        SettlementLabel(
            station_id=station.station_id,
            date_local=product.date_local,
            statistic=statistic,
            source=SettlementSource.NWS_CLI,
            input_source=f"nws_api:{product.product_id}",
            value=value,
            unit=Unit.F,
            bracket="",
            report_count=1,
            routine_report_count=1,
            parser_version=PARSER_VERSION,
        )
        for statistic, value in values
        if value is not None
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--stations", default=DEFAULT_STATIONS)
    parser.add_argument("--date", type=date.fromisoformat, default=None)
    parser.add_argument("--max-candidates", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    icaos = _parse_stations(args.stations)
    products: dict[str, CliProduct] = {}
    failures: list[tuple[str, str]] = []
    async with NwsCliClient(timeout=30) as client:
        for icao in icaos:
            location = NWS_CLI_LOCATIONS[icao]
            try:
                products[icao] = await client.fetch_latest(
                    location,
                    target_date=args.date,
                    max_candidates=args.max_candidates,
                )
            except Exception as exc:
                failures.append((icao, str(exc)))
                print(f"cli failed station={icao} location={location}: {exc}", file=sys.stderr)

    now = datetime.now(UTC)
    latest = max((product.issuance_time for product in products.values()), default=None)
    lag_s = int((now - latest).total_seconds()) if latest is not None else None
    status = "ok" if products and not failures else "degraded"

    labels: list[SettlementLabel] = []
    for icao, product in products.items():
        stations = _stations_for_icao(icao)
        for station in stations:
            labels.extend(_labels(product, station))
        print(
            f"cli station={icao} date={product.date_local} high={product.high_f} "
            f"low={product.low_f} issued={product.issuance_time} stations={len(stations)}"
        )
        if not stations:
            print(f"cli no active F stations for {icao}", file=sys.stderr)

    if args.dry_run:
        print(f"dry_run labels={len(labels)} failures={len(failures)}")
        return 0 if products else 1

    with PostgresStore(args.dsn) as store:
        inserted = sum(store.record_label(label) for label in labels)
        store.record_health("nws_cli", last_ts=latest, status=status, lag_s=lag_s)
        store.commit()
        counts = store.counts()

    print(
        f"products={len(products)} labels={len(labels)} inserted={inserted} "
        f"failures={len(failures)} latest={latest} lag_s={lag_s}"
    )
    print(f"db_counts={counts}")
    return 0 if products else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
