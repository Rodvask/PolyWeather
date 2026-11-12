#!/usr/bin/env python
"""Audit the historical daily-weather corpus for data-quality defects.

The report covers the signals that matter before training or benchmarking on
archived events:

- catalog validity: unknown cities, empty ladders, unit mismatches, labels;
- price coverage: tokens with no ``price_history`` rows and fidelity mix;
- snapshots: repeated event versions per slug (revisions);
- labels: settlement dates covered by at least one source;
- timezone/DST: event end date versus the station-local target date and
  whether the end timestamp falls inside the local day.

It reads Postgres only and never contacts venues.

Example:
    .venv/bin/python scripts/data_quality_report.py \
        --start 2025-01-01 --end 2025-12-31 --json
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from polyweather.data.gamma import GammaEvent, parse_gamma_event
from polyweather.domain.catalog import EventCatalog, build_event_catalog
from polyweather.domain.settlement import day_bounds_utc
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date: {value}") from exc


def classify_catalog_errors(errors: tuple[str, ...]) -> frozenset[str]:
    """Map catalog error strings to stable, count-friendly categories."""
    categories: set[str] = set()
    for error in errors:
        if "unit " in error and "!= station" in error:
            categories.add("unit_mismatch")
        elif "unsupported bracket label" in error:
            categories.add("unsupported_label")
        elif error == "empty ladder":
            categories.add("empty_ladder")
        elif (
            "lower tail" in error
            or "upper tail" in error
            or "gap/overlap" in error
        ):
            categories.add("ladder_shape")
        else:
            categories.add("other")
    return frozenset(categories)


def price_coverage(
    rows: list[tuple[str, int, int]],
    *,
    token_count: int,
) -> dict[str, object]:
    """Summarize ``(token_id, fidelity_min, points)`` rows."""
    tokens_seen = {token_id for token_id, _, _ in rows}
    fidelity = Counter()
    points = 0
    for _, fidelity_min, count in rows:
        fidelity[fidelity_min] += count
        points += count
    tokens_with_15 = {token_id for token_id, fidelity_min, _ in rows if fidelity_min == 15}
    return {
        "tokens": token_count,
        "tokens_with_prices": len(tokens_seen),
        "tokens_missing": token_count - len(tokens_seen),
        "tokens_without_15m": len(tokens_seen - tokens_with_15),
        "points": points,
        "fidelity": dict(sorted(fidelity.items())),
    }


def _event_local_date(event: GammaEvent, timezone: str) -> date | None:
    raw = event.raw.get("endDate")
    if not isinstance(raw, str):
        return None
    try:
        end = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return end.astimezone(ZoneInfo(timezone)).date()


def _ends_in_local_day(event: GammaEvent, target: date, timezone: str) -> bool | None:
    raw = event.raw.get("endDate")
    if not isinstance(raw, str):
        return None
    try:
        end = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    start_utc, end_utc = day_bounds_utc(target, timezone)
    return start_utc <= end < end_utc


def _is_dst_day(target: date, timezone: str) -> bool:
    start_utc, end_utc = day_bounds_utc(target, timezone)
    return end_utc - start_utc != timedelta(days=1)


def _load_events(store: PostgresStore, start: date, end: date) -> tuple[GammaEvent, ...]:
    rows = store.conn.execute(
        """
        SELECT DISTINCT ON (slug) slug, raw
        FROM event_snapshots
        WHERE raw->>'endDate' >= %s AND raw->>'endDate' < %s
        ORDER BY slug, observed_at DESC
        """,
        (start.isoformat(), (end + timedelta(days=1)).isoformat()),
    ).fetchall()
    return tuple(parse_gamma_event(raw) for _, raw in rows)


def _audit_timezones(
    catalogs: tuple[EventCatalog, ...],
    events_by_slug: dict[str, GammaEvent],
) -> dict[str, object]:
    end_date_local_mismatches = 0
    end_date_outside_target_day = 0
    dst_events = 0
    missing_end_date = 0
    examples: list[dict[str, str]] = []
    for catalog in catalogs:
        event = events_by_slug.get(catalog.event.slug or "")
        if event is None:
            continue
        local_date = _event_local_date(event, catalog.station.timezone)
        if local_date is None:
            missing_end_date += 1
            continue
        if local_date != catalog.ref.date:
            end_date_local_mismatches += 1
            examples.append(
                {
                    "slug": event.slug or "",
                    "target": catalog.ref.date.isoformat(),
                    "end_local": local_date.isoformat(),
                    "timezone": catalog.station.timezone,
                }
            )
        inside = _ends_in_local_day(event, catalog.ref.date, catalog.station.timezone)
        if inside is False:
            end_date_outside_target_day += 1
        if _is_dst_day(catalog.ref.date, catalog.station.timezone):
            dst_events += 1
    return {
        "end_date_local_mismatches": end_date_local_mismatches,
        "end_date_outside_target_day": end_date_outside_target_day,
        "dst_events": dst_events,
        "missing_end_date": missing_end_date,
        "local_date_mismatch_examples": examples[:5],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_parse_date, required=True)
    parser.add_argument("--end", type=_parse_date, required=True)
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    if args.top < 0:
        parser.error("--top must be non-negative")

    with PostgresStore(args.dsn) as store:
        events = _load_events(store, args.start, args.end)
        events_by_slug = {event.slug: event for event in events if event.slug}
        catalogs: list[EventCatalog] = []
        no_catalog: list[str] = []
        error_categories: Counter[str] = Counter()
        for event in events:
            catalog = build_event_catalog(event)
            if catalog is None:
                no_catalog.append(event.slug or event.event_id or "<unknown>")
                continue
            catalogs.extend((catalog,))
            error_categories.update(classify_catalog_errors(catalog.errors))
        catalogs_tuple = tuple(catalogs)

        tokens = sorted(
            {
                token
                for event in events
                for market in event.markets
                if (token := market.yes_token)
            }
        )
        price_rows: list[tuple[str, int, int]] = []
        if tokens:
            price_rows = [
                (str(token_id), int(fidelity_min), int(count))
                for token_id, fidelity_min, count in store.conn.execute(
                    """
                    SELECT token_id, fidelity_min, count(*)
                    FROM price_history
                    WHERE token_id = ANY(%s)
                    GROUP BY token_id, fidelity_min
                    """,
                    (tokens,),
                ).fetchall()
            ]

        snapshot_rows = store.conn.execute(
            """
            SELECT count(*), count(DISTINCT slug),
                   count(DISTINCT (slug, metadata_hash))
            FROM event_snapshots
            WHERE raw->>'endDate' >= %s AND raw->>'endDate' < %s
            """,
            (args.start.isoformat(), (args.end + timedelta(days=1)).isoformat()),
        ).fetchone()
        revised_slugs = store.conn.execute(
            """
            SELECT count(*) FROM (
                SELECT slug
                FROM event_snapshots
                WHERE raw->>'endDate' >= %s AND raw->>'endDate' < %s
                GROUP BY slug
                HAVING count(DISTINCT metadata_hash) > 1
            ) AS revised
            """,
            (args.start.isoformat(), (args.end + timedelta(days=1)).isoformat()),
        ).fetchone()[0]

        label_rows = store.conn.execute(
            """
            SELECT station_id, date_local, statistic, source
            FROM settlement_labels
            WHERE date_local >= %s AND date_local <= %s
            """,
            (args.start, args.end),
        ).fetchall()
        labels_by_key = {
            (str(station_id), date_local, str(statistic))
            for station_id, date_local, statistic, _source in label_rows
        }
        label_stations = {station_id for station_id, _, _ in labels_by_key}
        labelable_catalogs = [
            catalog
            for catalog in catalogs_tuple
            if catalog.station.station_id in label_stations
        ]
        labeled_catalogs = sum(
            1
            for catalog in labelable_catalogs
            if (catalog.station.station_id, catalog.ref.date, catalog.ref.kind)
            in labels_by_key
        )

    coverage = price_coverage(price_rows, token_count=len(tokens))
    timezone = _audit_timezones(catalogs_tuple, events_by_slug)
    report = {
        "window": {"start": args.start.isoformat(), "end": args.end.isoformat()},
        "events": {
            "total": len(events),
            "catalogs": len(catalogs_tuple),
            "no_catalog": len(no_catalog),
            "no_catalog_slugs": no_catalog[: args.top],
            "catalogs_with_errors": sum(1 for c in catalogs_tuple if c.errors),
            "error_categories": dict(sorted(error_categories.items())),
        },
        "prices": coverage,
        "snapshots": {
            "rows": int(snapshot_rows[0]),
            "slugs": int(snapshot_rows[1]),
            "versions": int(snapshot_rows[2]),
            "revised_slugs": int(revised_slugs),
        },
        "labels": {
            "rows": len(label_rows),
            "stations": len(label_stations),
            "catalogs_on_labeled_stations": len(labelable_catalogs),
            "catalogs_with_label": labeled_catalogs,
            "catalogs_missing_label": len(labelable_catalogs) - labeled_catalogs,
        },
        "timezone": timezone,
    }

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    events_info = report["events"]
    snapshots = report["snapshots"]
    labels = report["labels"]
    print(
        f"window={args.start}..{args.end} events={events_info['total']} "
        f"catalogs={events_info['catalogs']} no_catalog={events_info['no_catalog']} "
        f"catalogs_with_errors={events_info['catalogs_with_errors']}\n"
        f"prices tokens={coverage['tokens']} "
        f"with_prices={coverage['tokens_with_prices']} "
        f"missing={coverage['tokens_missing']} "
        f"without_15m={coverage['tokens_without_15m']} "
        f"points={coverage['points']} fidelity={coverage['fidelity']}\n"
        f"snapshots rows={snapshots['rows']} slugs={snapshots['slugs']} "
        f"versions={snapshots['versions']} revised_slugs={snapshots['revised_slugs']}\n"
        f"labels rows={labels['rows']} stations={labels['stations']} "
        f"catalogs_on_labeled_stations={labels['catalogs_on_labeled_stations']} "
        f"catalogs_with_label={labels['catalogs_with_label']} "
        f"catalogs_missing_label={labels['catalogs_missing_label']}\n"
        f"timezone end_date_local_mismatches={timezone['end_date_local_mismatches']} "
        f"end_date_outside_target_day={timezone['end_date_outside_target_day']} "
        f"dst_events={timezone['dst_events']}"
    )
    if error_categories:
        print("catalog error categories: " + ", ".join(
            f"{name}={count}" for name, count in sorted(error_categories.items())
        ))
    if no_catalog:
        print("no catalog: " + ", ".join(no_catalog[: args.top]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
