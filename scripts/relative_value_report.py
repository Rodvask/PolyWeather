#!/usr/bin/env python
"""Read-only relative-value diagnostic for ``YES_k + NO_j`` pairs.

The pair pays 2 if ``k`` settles, 0 if ``j`` settles, and 1 otherwise. It is a
long-``k``/short-``j`` relative bet, not a hedge. The report uses the persisted
lower bound for ``k`` and the upper bound for ``j``, mirrors the NO ask from the
YES bid, and charges both taker fees. Pairs are grouped by persisted
``event_id`` so v1 and v2 ladders can never mix. It never signs or sends an
order.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from polyweather.domain.stations import all_stations
from polyweather.execution.relative_value import pair_capacity, relative_value_edge
from polyweather.models.evaluation import station_decision_cutoff
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather"


@dataclass(frozen=True, slots=True)
class Book:
    best_bid: Decimal
    best_ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class Prediction:
    event_id: str
    token_id: str
    bracket: str
    probability_lcb: Decimal
    probability_ucb: Decimal


@dataclass(frozen=True, slots=True)
class PairRow:
    station: str
    event_id: str
    statistic: str
    k: str
    j: str
    edge: Decimal
    capacity: Decimal
    probability_lcb_k: Decimal
    probability_ucb_j: Decimal
    yes_ask_k: Decimal
    yes_bid_j: Decimal
    no_ask_j: Decimal
    fee: Decimal
    age_k_s: float
    age_j_s: float


def _fmt(value: Decimal | float | None, digits: int = 4) -> str:
    return "nan" if value is None else f"{float(value):.{digits}f}"


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _two_sided(book: Book) -> bool:
    return book.best_ask >= book.best_bid


def prediction_group_key(
    station_id: str,
    statistic: str,
    event_id: str | None,
) -> tuple[str, str, str] | None:
    """Return the ladder identity for a prediction, or None if it is unknown.

    A station/statistic can have a v1 and a v2 event during the protocol
    migration. Pairs must never mix brackets from different events.
    """
    if not event_id:
        return None
    return (station_id, statistic, event_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--cutoff-hour", type=int, default=15)
    parser.add_argument("--grace-minutes", type=int, default=15)
    parser.add_argument("--max-book-age-seconds", type=float, default=900.0)
    parser.add_argument("--fee-rate", type=Decimal, default=Decimal("0.05"))
    parser.add_argument("--min-edge", type=Decimal, default=Decimal("0"))
    parser.add_argument("--min-size", type=Decimal, default=Decimal("0"))
    parser.add_argument("--top", type=int, default=25)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not 0 <= args.cutoff_hour <= 23:
        parser.error("--cutoff-hour must be in 0..23")
    if args.grace_minutes < 0:
        parser.error("--grace-minutes must be non-negative")
    if args.max_book_age_seconds < 1:
        parser.error("--max-book-age-seconds must be positive")
    if not Decimal(0) <= args.fee_rate < Decimal(1):
        parser.error("--fee-rate must be in [0, 1)")
    if not Decimal(0) <= args.min_edge < Decimal(1):
        parser.error("--min-edge must be in [0, 1)")
    if args.min_size < 0:
        parser.error("--min-size must be non-negative")
    if args.top < 1:
        parser.error("--top must be positive")

    station_by_icao = {station.icao: station for station in all_stations()}
    now = datetime.now(UTC)
    counts: Counter[str] = Counter()
    rows: list[PairRow] = []

    with PostgresStore(args.dsn) as store:
        run = store.conn.execute(
            """
            SELECT target_date, model_version, as_of
            FROM prediction_runs WHERE run_id = %s
            """,
            (args.run_id,),
        ).fetchone()
        if run is None:
            print(f"run_id={args.run_id} not found")
            return 1
        target_date, model_version, as_of = run
        predictions = store.conn.execute(
            """
            SELECT station_id, statistic, event_id, yes_token, bracket_label,
                   probability_lcb, probability_ucb
            FROM bracket_predictions
            WHERE run_id = %s
            ORDER BY station_id, statistic, bracket_label
            """,
            (args.run_id,),
        ).fetchall()

        groups: dict[tuple[str, str, str], list[Prediction]] = defaultdict(list)
        for (
            station_id,
            statistic,
            event_id,
            token_id,
            bracket,
            p_lcb,
            p_ucb,
        ) in predictions:
            if token_id is None or p_lcb is None or p_ucb is None:
                counts["missing_prediction"] += 1
                continue
            key = prediction_group_key(
                str(station_id),
                str(statistic),
                str(event_id) if event_id is not None else None,
            )
            if key is None:
                counts["missing_event_id"] += 1
                continue
            groups[key].append(
                Prediction(
                    event_id=key[2],
                    token_id=str(token_id),
                    bracket=str(bracket),
                    probability_lcb=Decimal(str(p_lcb)),
                    probability_ucb=Decimal(str(p_ucb)),
                ),
            )

        for (station_id, statistic, event_id), group in groups.items():
            icao = station_id.rsplit(":", 1)[-1]
            station = station_by_icao.get(icao)
            if station is None:
                counts["unknown_station"] += len(group)
                continue
            cutoff = station_decision_cutoff(
                target_date,
                station_id,
                cutoff_hour=args.cutoff_hour,
                grace_minutes=args.grace_minutes,
            )
            if cutoff > now:
                counts["future_cutoff"] += len(group)
                continue
            if as_of > cutoff:
                counts["as_of_after_cutoff"] += len(group)
                continue

            token_ids = [prediction.token_id for prediction in group]
            records = store.conn.execute(
                """
                SELECT DISTINCT ON (token_id)
                       token_id, best_bid, best_ask, bid_size, ask_size, observed_at
                FROM book_snapshots
                WHERE token_id = ANY(%s) AND observed_at <= %s
                ORDER BY token_id, observed_at DESC
                """,
                (token_ids, cutoff),
            ).fetchall()
            books: dict[str, Book] = {}
            for token_id, best_bid, best_ask, bid_size, ask_size, observed_at in records:
                if (
                    best_bid is None
                    or best_ask is None
                    or bid_size is None
                    or ask_size is None
                ):
                    continue
                book = Book(
                    best_bid=Decimal(str(best_bid)),
                    best_ask=Decimal(str(best_ask)),
                    bid_size=Decimal(str(bid_size)),
                    ask_size=Decimal(str(ask_size)),
                    observed_at=observed_at,
                )
                if not _two_sided(book):
                    continue
                if (cutoff - observed_at).total_seconds() > args.max_book_age_seconds:
                    counts["stale_book"] += 1
                    continue
                if book.ask_size <= 0 or book.bid_size <= 0:
                    counts["zero_size"] += 1
                    continue
                books[token_id] = book

            usable = [
                (prediction, books[prediction.token_id])
                for prediction in group
                if prediction.token_id in books
            ]
            counts["usable_legs"] += len(usable)
            for left, _ in usable:
                for right, _ in usable:
                    if left.token_id == right.token_id:
                        continue
                    counts["pairs"] += 1
                    left_book = books[left.token_id]
                    right_book = books[right.token_id]
                    capacity = pair_capacity(
                        yes_ask_size_k=left_book.ask_size,
                        yes_bid_size_j=right_book.bid_size,
                    )
                    if capacity < args.min_size:
                        counts["thin_pair"] += 1
                        continue
                    value = relative_value_edge(
                        probability_lcb_k=left.probability_lcb,
                        probability_ucb_j=right.probability_ucb,
                        yes_ask_k=left_book.best_ask,
                        yes_bid_j=right_book.best_bid,
                        fee_rate=args.fee_rate,
                    )
                    if value.edge < args.min_edge:
                        counts["no_edge"] += 1
                        continue
                    rows.append(
                        PairRow(
                            station=icao,
                            event_id=event_id,
                            statistic=statistic,
                            k=left.bracket,
                            j=right.bracket,
                            edge=value.edge,
                            capacity=capacity,
                            probability_lcb_k=left.probability_lcb,
                            probability_ucb_j=right.probability_ucb,
                            yes_ask_k=left_book.best_ask,
                            yes_bid_j=right_book.best_bid,
                            no_ask_j=Decimal(1) - right_book.best_bid,
                            fee=value.fee,
                            age_k_s=(cutoff - left_book.observed_at).total_seconds(),
                            age_j_s=(cutoff - right_book.observed_at).total_seconds(),
                        ),
                    )

    rows.sort(key=lambda row: (-row.edge, -row.capacity, row.station, row.k, row.j))
    selected = rows[: args.top]
    payload = {
        "run_id": args.run_id,
        "target_date": target_date.isoformat(),
        "model_version": model_version,
        "as_of": as_of.isoformat(),
        "cutoff_hour": args.cutoff_hour,
        "counts": dict(sorted(counts.items())),
        "candidates": len(rows),
        "rows": [
            {key: _json_value(value) for key, value in asdict(row).items()}
            for row in selected
        ],
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    print(
        "station event kind k -> j edge capacity yes_ask yes_bid no_ask "
        "p_lcb p_ucb age_k_s age_j_s",
    )
    for row in selected:
        print(
            f"{row.station} {row.event_id} {row.statistic:<7} "
            f"{row.k:>14} -> {row.j:<14} "
            f"{_fmt(row.edge)} {_fmt(row.capacity, 2)} {_fmt(row.yes_ask_k)} "
            f"{_fmt(row.yes_bid_j)} {_fmt(row.no_ask_j)} "
            f"{_fmt(row.probability_lcb_k)} {_fmt(row.probability_ucb_j)} "
            f"{row.age_k_s:.1f} {row.age_j_s:.1f}",
        )
    print(
        f"run_id={args.run_id} target={target_date} model={model_version} "
        f"candidates={len(rows)} shown={len(selected)} "
        + " ".join(f"{key}={value}" for key, value in sorted(counts.items())),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
