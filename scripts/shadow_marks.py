#!/usr/bin/env python
"""Report indicative best-bid marks for open paper positions.

The mark is the latest stored YES bid at or before ``--as-of`` for a YES
position, and the mirror of the YES best ask (``1 - ask``) for a NO position,
which is the same complement contract its entry used. Missing quotes are
reported as unpriced, never as zero; stale marks are shown but excluded from the
fresh aggregate. This script is read-only and never places orders.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from polyweather.domain.shadow import ShadowPosition
from polyweather.ops.shadow_marks import (
    mark_age_seconds,
    mark_state,
    summarize_shadow_marks,
)
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


def _parse_as_of(raw: str) -> datetime:
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--as-of must be ISO-8601") from exc
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError("--as-of must include a timezone")
    return value


def _write_report(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(
                json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
            )
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _position_payload(
    position: ShadowPosition,
    as_of: datetime,
    max_book_age_seconds: int,
) -> dict[str, object]:
    age = mark_age_seconds(position, as_of=as_of)
    state = mark_state(
        position,
        as_of=as_of,
        max_book_age_seconds=max_book_age_seconds,
    )
    return {
        "target_date": position.target_date.isoformat(),
        "station_id": position.station_id,
        "statistic": position.statistic,
        "event_id": position.event_id,
        "decision_id": position.decision_id,
        "token_id": position.token_id,
        "shares": position.shares,
        "notional": position.notional,
        "fee": position.fee,
        "mark_bid": position.mark_bid,
        "mark_observed_at": (
            position.mark_observed_at.isoformat()
            if position.mark_observed_at is not None
            else None
        ),
        "mark_age_seconds": age,
        "mark_state": state,
        "included": state == "fresh",
        "unrealized_pnl": position.unrealized_pnl,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--as-of", type=_parse_as_of, default=None)
    parser.add_argument("--max-book-age-seconds", type=int, default=3600)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()
    as_of = args.as_of or datetime.now(UTC)
    if args.max_book_age_seconds <= 0:
        parser.error("--max-book-age-seconds must be positive")

    with PostgresStore(args.dsn) as store:
        positions, pnls = store.shadow_portfolio(as_of=as_of)
    summary = summarize_shadow_marks(
        positions,
        pnls,
        as_of=as_of,
        max_book_age_seconds=args.max_book_age_seconds,
    )
    payload = {
        "as_of": as_of.isoformat(),
        "max_book_age_seconds": args.max_book_age_seconds,
        "summary": {
            "open_positions": summary.open_positions,
            "priced_positions": summary.priced_positions,
            "marked_positions": summary.marked_positions,
            "stale_positions": summary.stale_positions,
            "unpriced_positions": summary.unpriced_positions,
            "cost": summary.cost,
            "fees": summary.fees,
            "marked_cost": summary.marked_cost,
            "marked_fees": summary.marked_fees,
            "market_value": summary.market_value,
            "unrealized_pnl": summary.unrealized_pnl,
            "realized_pnl": summary.realized_pnl,
            "oldest_mark": (
                summary.oldest_mark.isoformat()
                if summary.oldest_mark is not None
                else None
            ),
            "newest_mark": (
                summary.newest_mark.isoformat()
                if summary.newest_mark is not None
                else None
            ),
        },
        "positions": [
            _position_payload(position, as_of, args.max_book_age_seconds)
            for position in positions
        ],
    }
    if args.json_out is not None:
        _write_report(args.json_out, payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    print(
        f"shadow marks as_of={as_of.isoformat()} "
        f"max_book_age={args.max_book_age_seconds}s"
    )
    print(
        f"open={summary.open_positions} priced={summary.priced_positions} "
        f"marked={summary.marked_positions} stale={summary.stale_positions} "
        f"unpriced={summary.unpriced_positions} "
        f"cost={summary.cost:.4f} fees={summary.fees:.4f} "
        f"marked_cost={summary.marked_cost:.4f} "
        f"marked_fees={summary.marked_fees:.4f} "
        f"market_value={summary.market_value:.4f} "
        f"unrealized={summary.unrealized_pnl:.4f} "
        f"realized={summary.realized_pnl:.4f}"
    )
    for position in positions:
        age = mark_age_seconds(position, as_of=as_of)
        state = mark_state(
            position,
            as_of=as_of,
            max_book_age_seconds=args.max_book_age_seconds,
        )
        mark = "-" if position.mark_bid is None else f"{position.mark_bid:.4f}"
        pnl = (
            "-"
            if position.unrealized_pnl is None
            else f"{position.unrealized_pnl:.4f}"
        )
        print(
            f"  {position.station_id:8} {position.statistic:8} "
            f"{position.target_date.isoformat()} bid={mark} "
            f"age={'-' if age is None else f'{age:.0f}s'} "
            f"pnl={pnl} {state}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
