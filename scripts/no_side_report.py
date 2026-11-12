#!/usr/bin/env python
"""Read-only NO-side diagnostic from persisted predictions and stored books.

For each bracket, a NO ask is the complement of the YES bid. Using the
conservative bracket upper bound, ``NO value = 1 - p_ucb`` and the net edge is
``yes_bid - p_ucb - fee``. This script never signs or sends an order; it exists
to reject or document candidates, not to execute them.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from polyweather.domain.stations import all_stations
from polyweather.models.evaluation import station_decision_cutoff
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather"


@dataclass(frozen=True, slots=True)
class NoRow:
    station: str
    statistic: str
    bracket: str
    yes_bid: Decimal | None
    bid_size: Decimal | None
    p_ucb: Decimal
    edge: Decimal | None
    age_s: float
    decision: str


def is_point_in_time(*, as_of: datetime, cutoff: datetime) -> bool:
    """A prediction run is PIT only when it was generated at/before the cutoff."""
    return as_of <= cutoff


def yes_book_is_two_sided(
    best_bid: Decimal | None,
    best_ask: Decimal | None,
) -> bool:
    """A NO ask can be mirrored from a YES bid only in a two-sided, uncrossed book."""
    return best_bid is not None and best_ask is not None and best_ask >= best_bid


def no_edge(
    *,
    probability_ucb: Decimal,
    yes_bid: Decimal,
    fee_rate: Decimal,
) -> Decimal:
    """Return net NO edge per share from the YES bid and conservative p_ucb."""
    if not Decimal(0) <= probability_ucb <= Decimal(1):
        raise ValueError("probability_ucb must be in [0, 1]")
    if not Decimal(0) <= yes_bid <= Decimal(1):
        raise ValueError("yes_bid must be in [0, 1]")
    if not Decimal(0) <= fee_rate < Decimal(1):
        raise ValueError("fee_rate must be in [0, 1)")
    no_ask = Decimal(1) - yes_bid
    fee = fee_rate * no_ask * (Decimal(1) - no_ask)
    return (Decimal(1) - probability_ucb) - no_ask - fee


def _fmt(value: Decimal | float | None, digits: int = 4) -> str:
    return "nan" if value is None else f"{float(value):.{digits}f}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--cutoff-hour", type=int, default=15)
    parser.add_argument("--grace-minutes", type=int, default=15)
    parser.add_argument("--max-book-age-seconds", type=float, default=900.0)
    parser.add_argument("--fee-rate", type=Decimal, default=Decimal("0.05"))
    parser.add_argument("--min-edge", type=Decimal, default=Decimal("0"))
    parser.add_argument("--min-bid-size", type=Decimal, default=Decimal("0"))
    args = parser.parse_args()
    if not 0 <= args.cutoff_hour <= 23:
        parser.error("--cutoff-hour must be in 0..23")
    if args.grace_minutes < 0:
        parser.error("--grace-minutes must be non-negative")
    if args.max_book_age_seconds < 1:
        parser.error("--max-book-age-seconds must be positive")
    if not Decimal(0) <= args.min_edge < Decimal(1):
        parser.error("--min-edge must be in [0, 1)")

    station_by_icao = {station.icao: station for station in all_stations()}
    now = datetime.now(UTC)
    with PostgresStore(args.dsn) as store:
        run = store.conn.execute(
            """
            SELECT target_date, model_version, config, as_of
            FROM prediction_runs WHERE run_id = %s
            """,
            (args.run_id,),
        ).fetchone()
        if run is None:
            print(f"run_id={args.run_id} not found")
            return 1
        target_date, model_version, config, as_of = run
        if config.get("mode") != "nowcast" and not str(model_version).startswith("nowcast-"):
            print(f"run_id={args.run_id} is not a nowcast run: {model_version}")
            return 1
        predictions = store.conn.execute(
            """
            SELECT station_id, statistic, yes_token, bracket_label,
                   probability_ucb
            FROM bracket_predictions
            WHERE run_id = %s
            ORDER BY station_id, statistic, bracket_label
            """,
            (args.run_id,),
        ).fetchall()

        rows: list[NoRow] = []
        for station_id, statistic, yes_token, bracket_label, p_ucb in predictions:
            icao = str(station_id).rsplit(":", 1)[-1]
            station = station_by_icao.get(icao)
            if station is None or yes_token is None or p_ucb is None:
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        None,
                        None,
                        Decimal(str(p_ucb or 0)),
                        None,
                        0.0,
                        "missing_station_token_or_ucb",
                    ),
                )
                continue
            cutoff = station_decision_cutoff(
                target_date,
                icao,
                cutoff_hour=args.cutoff_hour,
                grace_minutes=args.grace_minutes,
            )
            if cutoff > now:
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        None,
                        None,
                        Decimal(str(p_ucb)),
                        None,
                        0.0,
                        "future_cutoff",
                    ),
                )
                continue
            if not is_point_in_time(as_of=as_of, cutoff=cutoff):
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        None,
                        None,
                        Decimal(str(p_ucb)),
                        None,
                        0.0,
                        "as_of_after_cutoff",
                    ),
                )
                continue
            book = store.conn.execute(
                """
                SELECT best_bid, best_ask, bid_size, observed_at
                FROM book_snapshots
                WHERE token_id = %s AND observed_at <= %s
                ORDER BY observed_at DESC LIMIT 1
                """,
                (yes_token, cutoff),
            ).fetchone()
            if book is None or book[0] is None:
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        None,
                        None,
                        Decimal(str(p_ucb)),
                        None,
                        0.0,
                        "no_yes_bid",
                    ),
                )
                continue
            yes_bid, yes_ask, bid_size, observed_at = book
            age = (cutoff - observed_at).total_seconds()
            if not yes_book_is_two_sided(yes_bid, yes_ask):
                decision = "one_sided_yes" if yes_ask is None else "crossed_book"
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        yes_bid,
                        None,
                        Decimal(str(p_ucb)),
                        None,
                        age,
                        decision,
                    ),
                )
                continue
            if age > args.max_book_age_seconds:
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        yes_bid,
                        None,
                        Decimal(str(p_ucb)),
                        None,
                        age,
                        "stale_book",
                    ),
                )
                continue
            if bid_size is not None and bid_size < args.min_bid_size:
                rows.append(
                    NoRow(
                        icao,
                        statistic,
                        bracket_label,
                        yes_bid,
                        None,
                        Decimal(str(p_ucb)),
                        None,
                        age,
                        "thin_bid",
                    ),
                )
                continue
            edge = no_edge(
                probability_ucb=Decimal(str(p_ucb)),
                yes_bid=yes_bid,
                fee_rate=args.fee_rate,
            )
            decision = "candidate" if edge >= args.min_edge else "no_edge"
            rows.append(
                NoRow(
                    icao,
                    statistic,
                    bracket_label,
                    yes_bid,
                    bid_size,
                    Decimal(str(p_ucb)),
                    edge,
                    age,
                    decision,
                ),
            )

    print("station kind bracket yes_bid bid_size p_ucb no_edge age_s decision")
    for row in rows:
        print(
            f"{row.station} {row.statistic:<7} {row.bracket:>14} {_fmt(row.yes_bid)} "
            f"{_fmt(row.bid_size, 2)} {_fmt(row.p_ucb)} {_fmt(row.edge)} "
            f"{row.age_s:.1f} {row.decision}",
        )
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.decision] = counts.get(row.decision, 0) + 1
    print(
        f"run_id={args.run_id} target={target_date} model={model_version} "
        f"rows={len(rows)} " + " ".join(f"{key}={value}" for key, value in sorted(counts.items())),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
