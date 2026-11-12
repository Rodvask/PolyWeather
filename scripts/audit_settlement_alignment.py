#!/usr/bin/env python
"""Compare resolved market winners with archived METAR settlement labels.

The backfilled ``settlement_labels`` rows have an empty bracket column because
the label backfill did not have the event ladder. This audit therefore compares
the label's rounded value against the winning bracket's numeric range, not the
label bracket string.

Example:
    .venv/bin/python scripts/audit_settlement_alignment.py \
        --start 2026-10-04 --end 2026-11-08 --kinds highest
"""

from __future__ import annotations

import argparse
import os
from collections import Counter
from datetime import date

from polyweather.domain.brackets import bracket_contains
from polyweather.domain.catalog import (
    EventCatalog,
    build_catalogs,
    select_preferred_catalogs,
)
from polyweather.domain.models import SettlementStatistic
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_CITIES = "los-angeles,houston,denver,seattle,miami"


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def settlement_alignment_counts(
    store: PostgresStore,
    *,
    start: date,
    end: date,
    cities: set[str],
    kinds: set[str],
) -> tuple[Counter[str], list[tuple[date, str, str, object, str | None]]]:
    """Count winner/label agreement without printing the audit report."""
    counts: Counter[str] = Counter()
    examples: list[tuple[date, str, str, object, str | None]] = []
    for catalog in select_preferred_catalogs(build_catalogs(store.latest_events(active=True))):
        ref = catalog.ref
        if (
            not catalog.event.closed
            or not start <= ref.date <= end
            or ref.city_slug not in cities
            or ref.kind not in kinds
        ):
            continue
        if catalog.resolution_icao and catalog.resolution_icao != catalog.station.icao:
            counts["station_mismatch"] += 1
            continue
        if catalog.errors:
            counts["catalog_errors"] += 1
            continue
        outcome = _resolved_outcome(catalog)
        if outcome is None:
            counts["no_outcome"] += 1
            continue
        winner = next(
            (item.bracket for item in catalog.markets if item.bracket.label == outcome),
            None,
        )
        label = store.latest_label(
            station_id=catalog.station.station_id,
            date_local=ref.date,
            statistic=SettlementStatistic(ref.kind),
        )
        if label is None or winner is None:
            counts["missing_label"] += 1
            continue
        counts["checked"] += 1
        if bracket_contains(winner, label[0]):
            counts["match"] += 1
        else:
            counts["mismatch"] += 1
            examples.append((ref.date, catalog.station.icao, outcome, label[0], winner.label))
    return counts, examples


def _resolved_outcome(catalog: EventCatalog) -> str | None:
    winners = [
        item.bracket.label
        for item in catalog.markets
        if item.market.closed
        and len(item.market.outcome_prices) >= 2
        and item.market.outcome_prices[0] >= 0.99
    ]
    return winners[0] if len(winners) == 1 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_parse_date, required=True)
    parser.add_argument("--end", type=_parse_date, required=True)
    parser.add_argument("--cities", default=DEFAULT_CITIES)
    parser.add_argument("--kinds", default="highest")
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    cities = {city.strip() for city in args.cities.split(",") if city.strip()}
    kinds = {kind.strip() for kind in args.kinds.split(",") if kind.strip()}
    invalid = kinds - {"highest", "lowest"}
    if invalid:
        parser.error(f"invalid kinds: {sorted(invalid)}")

    with PostgresStore(args.dsn) as store:
        counts, examples = settlement_alignment_counts(
            store,
            start=args.start,
            end=args.end,
            cities=cities,
            kinds=kinds,
        )

    print(
        " ".join(f"{key}={counts[key]}" for key in sorted(counts))
        + f" total_checked={counts['checked']}",
    )
    for example in examples[:20]:
        print("MISMATCH", *example)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
