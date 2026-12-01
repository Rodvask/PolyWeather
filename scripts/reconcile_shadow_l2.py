"""Reconcile persisted paper fills against the in-repo L2 matching engine.

For each stored YES-side ``shadow_decisions`` BUY, load the exact L2 book at
``book_observed_at``, rebuild the plan limit from ``probability_lcb`` and the
venue tick, and replay the same quantity through the fill engine. NO-side BUYs
are skipped: they were priced on the mirrored bid ladder of the YES book and an
entry replay against the ask side would compare different contracts. This measures the
fill-model error that the paper path cannot see: depth walking, per-level fees,
and engine rounding.

This is read-only. It does not place orders or modify shadow decisions.

Example:
    .venv/bin/python scripts/reconcile_shadow_l2.py --run-id 62
    .venv/bin/python scripts/reconcile_shadow_l2.py --all
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal

from polyweather.data.clob import OrderBook
from polyweather.execution.fill_engine import (
    BookSnapshot,
    Level,
    run_l2_entry_backtest,
)
from polyweather.execution.replay import datetime_to_ns
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _snapshot(observed_at: datetime, book: OrderBook) -> BookSnapshot:
    return BookSnapshot(
        ts_ns=datetime_to_ns(observed_at),
        bids=tuple(Level(level.price, level.size) for level in book.bids),
        asks=tuple(Level(level.price, level.size) for level in book.asks),
    )


def _plan_limit(probability_lcb: Decimal, tick_size: Decimal | None) -> Decimal:
    tick = tick_size if tick_size is not None and tick_size > 0 else Decimal("0.001")
    limit = min(Decimal("0.999"), probability_lcb)
    return (limit / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def _buy_decisions(store: PostgresStore, *, run_id: int | None) -> list[tuple[object, ...]]:
    """Return the persisted YES-side BUYs this script can replay."""
    where = "decision = 'BUY' AND fill_shares > 0 AND side = 'YES'"
    params: list[object] = []
    if run_id is not None:
        where += " AND run_id = %s"
        params.append(run_id)
    return list(
        store.conn.execute(
            f"""
            SELECT decision_id, run_id, yes_token, market_id, bracket_label,
                   fill_shares, fill_average_price, fill_fee, probability_lcb,
                   book_observed_at, config, outcome, pnl
            FROM shadow_decisions
            WHERE {where}
            ORDER BY decision_id
            """,
            params,
        ).fetchall(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument("--all", action="store_true", help="reconcile every BUY")
    args = parser.parse_args()
    if args.run_id is None and not args.all:
        parser.error("pass --run-id or --all")

    with PostgresStore(args.dsn) as store:
        decisions = _buy_decisions(store, run_id=args.run_id)

        rows: list[tuple[object, ...]] = []
        skipped = 0
        for (
            decision_id,
            run_id,
            token_id,
            market_id,
            bracket,
            paper_shares,
            paper_average,
            paper_fee,
            probability_lcb,
            observed_at,
            config,
            outcome,
            paper_pnl,
        ) in decisions:
            if (
                token_id is None
                or observed_at is None
                or probability_lcb is None
                or paper_shares is None
                or paper_average is None
                or paper_fee is None
            ):
                skipped += 1
                continue
            stored = store.latest_book(token_id, as_of=observed_at)
            if stored is None:
                skipped += 1
                continue
            book_ts, book = stored
            if book_ts != observed_at:
                skipped += 1
                continue
            try:
                snapshot = _snapshot(book_ts, book)
            except ValueError:
                skipped += 1
                continue
            limit = _plan_limit(Decimal(probability_lcb), book.tick_size)
            if limit <= 0:
                skipped += 1
                continue
            fee_rate = Decimal(str((config or {}).get("fee_rate", 0.05)))
            settlement_price = None
            if outcome is not None:
                settlement_price = Decimal("1") if outcome else Decimal("0")
            try:
                result = run_l2_entry_backtest(
                    token_id=token_id,
                    market_id=market_id,
                    books=[snapshot],
                    quantity=Decimal(paper_shares),
                    limit_price=limit,
                    fee_rate=fee_rate,
                    settlement_price=settlement_price,
                    description=bracket or "",
                )
            except ValueError:
                skipped += 1
                continue
            rows.append(
                (
                    decision_id,
                    run_id,
                    token_id,
                    bracket,
                    paper_shares,
                    paper_average,
                    paper_fee,
                    result.filled_quantity,
                    result.average_price,
                    result.commission,
                    limit,
                    paper_pnl,
                    result.account_pnl,
                ),
            )

    if not rows:
        print(f"no reconcileable BUY decisions; skipped={skipped}")
        return 0

    max_shares_delta = Decimal(0)
    max_average_delta = Decimal(0)
    max_fee_delta = Decimal(0)
    max_pnl_delta = Decimal(0)
    settled = 0
    for row in rows:
        (
            decision_id,
            run_id,
            token_id,
            bracket,
            paper_shares,
            paper_average,
            paper_fee,
            engine_shares,
            engine_average,
            engine_fee,
            limit,
            paper_pnl,
            engine_pnl,
        ) = row
        shares_delta = engine_shares - Decimal(paper_shares)
        average_delta = engine_average - Decimal(paper_average)
        fee_delta = engine_fee - Decimal(paper_fee)
        max_shares_delta = max(max_shares_delta, abs(shares_delta))
        max_average_delta = max(max_average_delta, abs(average_delta))
        max_fee_delta = max(max_fee_delta, abs(fee_delta))
        pnl_text = "pnl=n/a"
        if paper_pnl is not None and engine_pnl is not None:
            pnl_delta = engine_pnl - Decimal(paper_pnl)
            max_pnl_delta = max(max_pnl_delta, abs(pnl_delta))
            settled += 1
            pnl_text = (
                f"paper_pnl={paper_pnl} engine_pnl={engine_pnl} "
                f"delta_pnl={pnl_delta}"
            )
        print(
            f"decision={decision_id} run={run_id} token={token_id[:12]} "
            f"bracket={bracket} limit={limit} "
            f"paper={paper_shares}@{paper_average} fee={paper_fee} "
            f"engine={engine_shares}@{engine_average} fee={engine_fee} "
            f"delta_shares={shares_delta} delta_avg={average_delta} "
            f"delta_fee={fee_delta} {pnl_text}",
        )
    print(
        f"reconciled={len(rows)} settled={settled} skipped={skipped} "
        f"max_abs_shares_delta={max_shares_delta} "
        f"max_abs_average_delta={max_average_delta} "
        f"max_abs_fee_delta={max_fee_delta} "
        f"max_abs_pnl_delta={max_pnl_delta}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
