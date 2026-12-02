#!/usr/bin/env python
"""Report post-fill markouts for persisted shadow BUY decisions.

For each YES-side BUY, compare the simulated fill with the latest executable
quote at or near ``entry + horizon``. NO-side BUYs are skipped: their markout
lives on the NO token's book, which the collector does not store, and reading
the YES book would report the wrong contract. Positive net markout means the YES price rose
after the fill; negative means the fill was followed by a worse price. The
net markout exits at the bid and charges the recorded fee per share.

This is read-only; it never places orders or changes shadow decisions.

Example:
    .venv/bin/python scripts/markout_report.py --start 2026-11-10 --end 2026-11-12
    .venv/bin/python scripts/markout_report.py --horizons 1,5,60 --json
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, timedelta
from decimal import Decimal

from polyweather.ops.markouts import MarkoutRow, summarize_markouts
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
DEFAULT_HORIZONS = (1, 5, 60)


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _horizons(value: str) -> tuple[int, ...]:
    try:
        parsed = tuple(sorted({int(item.strip()) for item in value.split(",") if item.strip()}))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("horizons must be comma-separated integers") from exc
    if not parsed or any(horizon <= 0 for horizon in parsed):
        raise argparse.ArgumentTypeError("horizons must be positive")
    return parsed


def _rows(
    store: PostgresStore,
    *,
    start: date,
    end: date,
    horizons: tuple[int, ...],
    max_quote_gap_seconds: int,
) -> tuple[list[MarkoutRow], dict[int, int], int]:
    decisions = store.conn.execute(
        """
        SELECT d.decision_id, d.run_id, r.target_date, d.station_id, d.yes_token,
               d.book_observed_at, d.fill_average_price, d.fee_per_share, d.best_ask
        FROM shadow_decisions d
        JOIN prediction_runs r ON r.run_id = d.run_id
        WHERE d.decision = 'BUY'
          AND d.side = 'YES'
          AND d.fill_shares > 0
          AND r.target_date >= %s
          AND r.target_date <= %s
        ORDER BY d.decision_id
        """,
        (start, end),
    ).fetchall()

    rows: list[MarkoutRow] = []
    missing: dict[int, int] = {horizon: 0 for horizon in horizons}
    for (
        decision_id,
        run_id,
        target_date,
        station_id,
        token_id,
        entry_at,
        fill_price,
        fee_per_share,
        entry_best_ask,
    ) in decisions:
        if token_id is None:
            for horizon in horizons:
                missing[horizon] += 1
            continue
        for horizon in horizons:
            target = entry_at + timedelta(minutes=horizon)
            lower = target - timedelta(
                seconds=min(horizon * 60, max_quote_gap_seconds),
            )
            quote = store.conn.execute(
                """
                SELECT observed_at, bid_price, ask_price
                FROM quote_ticks
                WHERE token_id = %s
                  AND observed_at > %s
                  AND observed_at <= %s
                  AND observed_at >= %s
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (token_id, entry_at, target, lower),
            ).fetchone()
            if quote is None:
                missing[horizon] += 1
                continue
            quote_at, bid, ask = quote
            rows.append(
                MarkoutRow(
                    decision_id=int(decision_id),
                    run_id=int(run_id),
                    station_id=str(station_id),
                    target_date=target_date,
                    horizon_minutes=horizon,
                    fill_price=Decimal(fill_price),
                    fee_per_share=Decimal(fee_per_share),
                    entry_at=entry_at,
                    quote_at=quote_at,
                    bid=Decimal(bid) if bid is not None else None,
                    ask=Decimal(ask) if ask is not None else None,
                    entry_best_ask=(
                        Decimal(entry_best_ask)
                        if entry_best_ask is not None
                        else None
                    ),
                ),
            )
    return rows, missing, len(decisions)


def _text(report: dict[str, object], *, missing: dict[int, int]) -> None:
    print(
        f"shadow markouts buy_decisions={report['buy_decisions']} "
        f"decisions_with_markouts={report['decisions_with_markouts']} "
        f"rows={report['markout_rows']}",
    )
    print(
        "horizon n mid_n bid_n mean_gross_mid median_gross_mid "
        "mean_net_bid median_net_bid mean_bps win_rate quote_lag_s "
        "mean_entry_slip max_entry_slip swept missing",
    )
    for horizon, summary in report["by_horizon"].items():  # type: ignore[union-attr]
        values = summary  # type: ignore[assignment]
        print(
            f"{horizon:>7} {values['n']} {values['mid_n']} {values['bid_n']} "
            f"{_format(values['mean_gross_mid'])} "
            f"{_format(values['median_gross_mid'])} "
            f"{_format(values['mean_net_bid'])} "
            f"{_format(values['median_net_bid'])} "
            f"{_format(values['mean_return_bps'])} "
            f"{_format(values['win_rate'])} "
            f"{_format(values['avg_quote_lag_s'])} "
            f"{_format(values['mean_entry_slippage'])} "
            f"{_format(values['max_entry_slippage'])} "
            f"{values['swept_entry_n']} "
            f"{missing.get(int(horizon), 0)}",
        )
    for station, by_horizon in report["by_station"].items():  # type: ignore[union-attr]
        print(f"  {station}")
        for horizon, summary in by_horizon.items():
            values = summary  # type: ignore[assignment]
            print(
                f"    {horizon:>4}m n={values['n']} "
                f"mean_net_bid={_format(values['mean_net_bid'])} "
                f"win_rate={_format(values['win_rate'])}",
            )


def _format(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_date, default=date.today() - timedelta(days=7))
    parser.add_argument("--end", type=_date, default=date.today())
    parser.add_argument(
        "--horizons",
        type=_horizons,
        default=DEFAULT_HORIZONS,
        help="comma-separated markout horizons in minutes (default: 1,5,60)",
    )
    parser.add_argument(
        "--max-quote-gap-seconds",
        type=int,
        default=300,
        help="maximum distance from the horizon to accept a quote (default: 300)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.max_quote_gap_seconds <= 0:
        parser.error("--max-quote-gap-seconds must be positive")

    with PostgresStore(args.dsn) as store:
        rows, missing, decisions = _rows(
            store,
            start=args.start,
            end=args.end,
            horizons=args.horizons,
            max_quote_gap_seconds=args.max_quote_gap_seconds,
        )
    report = summarize_markouts(rows)
    report["start"] = args.start.isoformat()
    report["end"] = args.end.isoformat()
    report["horizons_minutes"] = list(args.horizons)
    report["max_quote_gap_seconds"] = args.max_quote_gap_seconds
    report["buy_decisions"] = decisions
    report["decisions_with_markouts"] = len({row.decision_id for row in rows})
    report["missing_by_horizon"] = {
        str(horizon): count for horizon, count in sorted(missing.items())
    }
    report["rows"] = [
        {
            "decision_id": row.decision_id,
            "run_id": row.run_id,
            "station_id": row.station_id,
            "target_date": row.target_date.isoformat(),
            "horizon_minutes": row.horizon_minutes,
            "entry_at": row.entry_at.isoformat(),
            "quote_at": row.quote_at.isoformat(),
            "fill_price": str(row.fill_price),
            "fee_per_share": str(row.fee_per_share),
            "entry_best_ask": (
                str(row.entry_best_ask) if row.entry_best_ask is not None else None
            ),
            "entry_slippage": (
                str(row.entry_slippage())
                if row.entry_slippage() is not None
                else None
            ),
            "swept_entry": (
                row.entry_slippage() > Decimal("0.001")
                if row.entry_slippage() is not None
                else None
            ),
            "bid": str(row.bid) if row.bid is not None else None,
            "ask": str(row.ask) if row.ask is not None else None,
            "gross_mid": str(row.gross_mid()) if row.gross_mid() is not None else None,
            "net_bid": str(row.net_bid()) if row.net_bid() is not None else None,
            "return_bps": str(row.return_bps()) if row.return_bps() is not None else None,
        }
        for row in rows
    ]
    report["decisions_without_any_quote"] = decisions - len(
        {row.decision_id for row in rows},
    )

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        _text(report, missing=missing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
