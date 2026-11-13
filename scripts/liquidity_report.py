#!/usr/bin/env python
"""Report stored top-of-book liquidity by target date, station, kind and protocol.

This is a read-only, multi-day companion to ``spread_report.py``: it reads the
append-only ``book_snapshots`` archive instead of hitting the live CLOB. With
``--cutoff-hour`` it keeps only the latest book at or before each station's
local decision cutoff; without it, it summarizes the full stored day. It does
not score models or place orders. v1 and v2 are reported separately so an
empty v2 book does not dilute the v1 two-sided count.
"""

from __future__ import annotations

import argparse
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from polyweather.domain.slugs import parse_weather_event_slug
from polyweather.domain.stations import all_stations
from polyweather.models.evaluation import station_decision_cutoff
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather"

BookRow = tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]


@dataclass(frozen=True, slots=True)
class BookRecord:
    target: date
    station: str
    kind: str
    version: str
    market_id: str
    question: str
    observed_at: datetime
    bid: Decimal | None
    ask: Decimal | None
    bid_size: Decimal | None
    ask_size: Decimal | None


@dataclass(frozen=True, slots=True)
class LiquidityStats:
    books: int
    two_sided: int
    one_sided: int
    empty: int
    spread_median_c: float | None
    spread_p90_c: float | None
    depth_median: float | None


def _p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(0.9 * len(ordered)) - 1)]


def _summarize(rows: list[BookRow]) -> LiquidityStats:
    spreads: list[float] = []
    depths: list[float] = []
    two_sided = one_sided = empty = 0
    for bid, ask, bid_size, ask_size in rows:
        has_bid = bid is not None
        has_ask = ask is not None
        if has_bid and has_ask:
            two_sided += 1
            spreads.append(float(ask - bid) * 100.0)
            depths.append(float((bid_size or 0) + (ask_size or 0)))
        elif has_bid or has_ask:
            one_sided += 1
        else:
            empty += 1
    return LiquidityStats(
        books=len(rows),
        two_sided=two_sided,
        one_sided=one_sided,
        empty=empty,
        spread_median_c=statistics.median(spreads) if spreads else None,
        spread_p90_c=_p90(spreads),
        depth_median=statistics.median(depths) if depths else None,
    )


def _fmt(value: float | None, digits: int = 2) -> str:
    return "nan" if value is None else f"{value:.{digits}f}"


def _load_rows(store: PostgresStore, *, start: date, end: date) -> list[BookRecord]:
    rows = store.conn.execute(
        """
        WITH latest_market AS (
            SELECT DISTINCT ON (market_id)
                   market_id, event_slug, question, token_yes, version
            FROM market_snapshots
            ORDER BY market_id, snapshot_id DESC
        )
        SELECT b.market_id, b.observed_at, m.event_slug, m.question, m.version,
               b.best_bid, b.best_ask, b.bid_size, b.ask_size
        FROM book_snapshots b
        JOIN latest_market m USING (market_id)
        WHERE b.observed_at >= %s
          AND b.observed_at < %s
          AND b.token_id = m.token_yes
        """,
        (
            datetime.combine(start, datetime.min.time(), tzinfo=UTC),
            datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=UTC),
        ),
    ).fetchall()
    station_by_city = {
        station.slug_city: station.icao
        for station in all_stations()
        if station.slug_city is not None
    }
    records: list[BookRecord] = []
    for (
        market_id,
        observed_at,
        event_slug,
        question,
        version,
        bid,
        ask,
        bid_size,
        ask_size,
    ) in rows:
        ref = parse_weather_event_slug(str(event_slug))
        if ref is None:
            continue
        station = station_by_city.get(ref.city_slug)
        if station is None:
            continue
        records.append(
            BookRecord(
                target=ref.date,
                station=station,
                kind=ref.kind,
                version=str(version or "?"),
                market_id=str(market_id),
                question=str(question),
                observed_at=observed_at,
                bid=bid,
                ask=ask,
                bid_size=bid_size,
                ask_size=ask_size,
            ),
        )
    return records


def _latest_at_cutoff(
    records: list[BookRecord],
    *,
    cutoff_hour: int,
    now: datetime,
) -> tuple[list[BookRecord], int]:
    latest: dict[tuple[date, str, str, str], BookRecord] = {}
    future: set[tuple[date, str, str]] = set()
    for record in records:
        cutoff = station_decision_cutoff(
            record.target,
            record.station,
            cutoff_hour=cutoff_hour,
            grace_minutes=0,
        )
        if cutoff > now:
            future.add((record.target, record.station, record.kind))
            continue
        if record.observed_at > cutoff:
            continue
        key = (record.target, record.station, record.kind, record.market_id)
        current = latest.get(key)
        if current is None or record.observed_at > current.observed_at:
            latest[key] = record
    return list(latest.values()), len(future)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=2),
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=1),
    )
    parser.add_argument(
        "--cutoff-hour",
        type=int,
        default=None,
        help="station-local cutoff; latest book per market at/before it",
    )
    parser.add_argument(
        "--detail",
        action="store_true",
        help="print each bracket at the cutoff; requires --cutoff-hour",
    )
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    if args.cutoff_hour is not None and not 0 <= args.cutoff_hour <= 23:
        parser.error("--cutoff-hour must be in 0..23")
    if args.detail and args.cutoff_hour is None:
        parser.error("--detail requires --cutoff-hour")

    with PostgresStore(args.dsn) as store:
        records = _load_rows(store, start=args.start, end=args.end)
    now = datetime.now(UTC)
    future_groups = 0
    ages: dict[tuple[date, str, str], list[float]] = defaultdict(list)
    if args.cutoff_hour is not None:
        records, future_groups = _latest_at_cutoff(
            records,
            cutoff_hour=args.cutoff_hour,
            now=now,
        )
        for record in records:
            cutoff = station_decision_cutoff(
                record.target,
                record.station,
                cutoff_hour=args.cutoff_hour,
                grace_minutes=0,
            )
            ages[(record.target, record.station, record.kind)].append(
                max(0.0, (cutoff - record.observed_at).total_seconds()),
            )

    groups: dict[tuple[date, str, str, str], list[BookRow]] = defaultdict(list)
    for record in records:
        groups[(record.target, record.station, record.kind, record.version)].append(
            (record.bid, record.ask, record.bid_size, record.ask_size),
        )

    if args.detail:
        print(
            "target station kind version cutoff market question bid ask spread_c "
            "bid_size ask_size depth age_s",
        )
        for record in sorted(
            records,
            key=lambda row: (
                row.target,
                row.station,
                row.kind,
                row.version,
                row.question,
            ),
        ):
            cutoff = station_decision_cutoff(
                record.target,
                record.station,
                cutoff_hour=args.cutoff_hour,
                grace_minutes=0,
            )
            spread = (
                None
                if record.bid is None or record.ask is None
                else (record.ask - record.bid) * 100
            )
            depth = (
                None
                if record.bid_size is None and record.ask_size is None
                else (record.bid_size or 0) + (record.ask_size or 0)
            )
            print(
                f"{record.target.isoformat()} {record.station} {record.kind:<7} "
                f"{record.version:<3} {args.cutoff_hour} {record.market_id} "
                f"{record.question[:60]!r} "
                f"{record.bid} {record.ask} {_fmt(None if spread is None else float(spread))} "
                f"{record.bid_size} {record.ask_size} {depth} "
                f"{(cutoff - record.observed_at).total_seconds():.1f}",
            )

    print(
        "target station kind version cutoff books two_sided one_sided empty "
        "spread_med_c spread_p90_c depth_med age_med_s",
    )
    for (target, station, kind, version), group in sorted(groups.items()):
        stats = _summarize(group)
        age = ages.get((target, station, kind))
        print(
            f"{target.isoformat()} {station} {kind:<7} {version:<3} "
            f"{'none' if args.cutoff_hour is None else str(args.cutoff_hour)} "
            f"{stats.books} {stats.two_sided} {stats.one_sided} {stats.empty} "
            f"{_fmt(stats.spread_median_c)} {_fmt(stats.spread_p90_c)} "
            f"{_fmt(stats.depth_median)} "
            f"{_fmt(None if not age else statistics.median(age))}",
        )
    print(f"groups={len(groups)} books={len(records)} future_cutoff_groups={future_groups}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
