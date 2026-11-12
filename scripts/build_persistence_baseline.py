#!/usr/bin/env python
"""Build the persistence baseline as derived previous-day forecasts.

For each target local date ``D`` and statistic, persistence uses the observed
extreme from ``D-1`` as the forecast. The derived row is stored in
``previous_daily_forecasts`` with ``model='persistence'`` and
``source='derived_persistence'`` so the existing benchmark and residual-model
code can evaluate it without a second code path. Labels use the same
``source='metar_routine'`` / ``input_source='iem_asos'`` selection as
``training_samples``, with the latest revision per key.

Availability assumption: the prior-day METAR-derived label is assumed to be
available at local midnight, which is the ``fetched_at`` timestamp. Official CLI
settlement can occur later, so this baseline is optimistic relative to the
official product's publication time.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from polyweather.data.previous import PreviousDailyForecast
from polyweather.domain.models import SettlementStatistic, Unit
from polyweather.domain.stations import initial_stations
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
MODEL = "persistence"
SOURCE = "derived_persistence"


def _parse_unit(value: object) -> Unit:
    normalized = str(value).replace("°", "").upper()
    if normalized not in {"C", "F"}:
        raise ValueError(f"unsupported temperature unit: {value!r}")
    return Unit(normalized)


def _to_c(value: Decimal, unit: Unit) -> Decimal:
    if unit is Unit.C:
        return value
    return (value - Decimal(32)) * Decimal(5) / Decimal(9)


def _date_range(
    store: PostgresStore,
    *,
    source: str,
    input_source: str,
    start: date | None,
    end: date | None,
) -> tuple[date, date]:
    row = store.conn.execute(
        """
        SELECT min(date_local), max(date_local)
        FROM settlement_labels
        WHERE source = %s AND input_source = %s
        """,
        (source, input_source),
    ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        raise ValueError(
            f"no settlement labels for source={source!r} "
            f"input_source={input_source!r}",
        )
    first_label, last_label = row
    resolved_start = start if start is not None else first_label + timedelta(days=1)
    resolved_end = end if end is not None else last_label
    if resolved_end < resolved_start:
        raise ValueError("end date must be on or after start date")
    return resolved_start, resolved_end


def _latest_labels(
    store: PostgresStore,
    *,
    source: str,
    input_source: str,
    start: date,
    end: date,
) -> dict[tuple[str, date, SettlementStatistic], tuple[Decimal, Unit]]:
    rows = store.conn.execute(
        """
        WITH latest_labels AS (
            SELECT DISTINCT ON (station_id, date_local, statistic)
                station_id, date_local, statistic, value, unit
            FROM settlement_labels
            WHERE source = %s AND input_source = %s
            ORDER BY station_id, date_local, statistic,
                     computed_at DESC, revision DESC, label_id DESC
        )
        SELECT station_id, date_local, statistic, value, unit
        FROM latest_labels
        WHERE date_local >= %s AND date_local <= %s
        """,
        (source, input_source, start, end),
    ).fetchall()
    return {
        (
            str(station_id),
            date_local,
            SettlementStatistic(str(statistic)),
        ): (Decimal(value), _parse_unit(unit))
        for station_id, date_local, statistic, value, unit in rows
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--source", default="metar_routine")
    parser.add_argument("--input-source", default="iem_asos")
    parser.add_argument(
        "--stations",
        default=",".join(station.icao for station in initial_stations()),
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="delete existing derived rows in the target range before inserting",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    requested = {value.strip().upper() for value in args.stations.split(",") if value.strip()}
    stations = [station for station in initial_stations() if station.icao in requested]
    if not stations:
        parser.error("no known stations selected")

    with PostgresStore(args.dsn) as store:
        try:
            start, end = _date_range(
                store,
                source=args.source,
                input_source=args.input_source,
                start=args.start,
                end=args.end,
            )
            labels = _latest_labels(
                store,
                source=args.source,
                input_source=args.input_source,
                start=start - timedelta(days=1),
                end=end,
            )
            rows: list[PreviousDailyForecast] = []
            skipped = 0
            target = start
            while target <= end:
                previous = target - timedelta(days=1)
                for station in stations:
                    for statistic in SettlementStatistic:
                        observed = labels.get((station.station_id, previous, statistic))
                        if observed is None:
                            skipped += 1
                            continue
                        value, unit = observed
                        fetched_at = datetime.combine(
                            target,
                            time(0),
                            tzinfo=ZoneInfo(station.timezone),
                        ).astimezone(UTC)
                        rows.append(
                            PreviousDailyForecast(
                                station_id=station.station_id,
                                model=MODEL,
                                lead_days=1,
                                date_local=target,
                                statistic=statistic,
                                value=_to_c(value, unit),
                                unit="°C",
                                hour_count=24,
                                source=SOURCE,
                                fetched_at=fetched_at,
                            ),
                        )
                target += timedelta(days=1)

            deleted = 0
            inserted = 0
            if not args.dry_run:
                if args.replace:
                    cursor = store.conn.execute(
                        """
                        DELETE FROM previous_daily_forecasts
                        WHERE model = %s AND source = %s
                          AND date_local >= %s AND date_local <= %s
                        """,
                        (MODEL, SOURCE, start, end),
                    )
                    deleted = max(cursor.rowcount, 0)
                inserted = store.record_previous_daily(rows)
                store.commit()
        except Exception:
            store.conn.rollback()
            raise

        print(
            f"model={MODEL} source={SOURCE} window={start}..{end} "
            f"rows={len(rows)} inserted={inserted} deleted={deleted} skipped={skipped}",
        )
        if args.dry_run:
            print("dry_run=true")
        return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
