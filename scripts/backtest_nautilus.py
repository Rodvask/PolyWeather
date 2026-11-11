"""Single-quote Nautilus entry-fill and settlement check.

Example:
    .venv/bin/python scripts/backtest_nautilus.py \
      --token-id 123456 --market-id 0xabc \
      --quote 1700000000000000000,0.49,0.50,100,100 \
      --quantity 10 --limit 0.50 --settlement yes

Quote format: ``ts_ns,bid,ask,bid_size,ask_size``. Repeat ``--quote`` for a
short quote sequence; the IOC is evaluated at the first quote at or after the
first timestamp (or ``--entry-ts-ns``).
"""

from __future__ import annotations

import argparse
from decimal import Decimal

from polyweather.execution.nautilus_backtest import Quote, run_entry_backtest


def _parse_quote(value: str) -> Quote:
    parts = value.split(",")
    if len(parts) != 5:
        raise argparse.ArgumentTypeError("quote must be ts_ns,bid,ask,bid_size,ask_size")
    try:
        ts_ns, bid, ask, bid_size, ask_size = parts
        return Quote(
            ts_ns=int(ts_ns),
            bid=Decimal(bid),
            ask=Decimal(ask),
            bid_size=Decimal(bid_size),
            ask_size=Decimal(ask_size),
        )
    except (ValueError, ArithmeticError) as exc:
        raise argparse.ArgumentTypeError(f"invalid quote: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-id", required=True)
    parser.add_argument("--market-id", required=True)
    parser.add_argument("--quote", action="append", type=_parse_quote, required=True)
    parser.add_argument("--quantity", type=Decimal, required=True)
    parser.add_argument("--limit", type=Decimal, required=True)
    parser.add_argument("--entry-ts-ns", type=int)
    parser.add_argument("--fee-rate", type=Decimal, default=Decimal("0.05"))
    parser.add_argument("--settlement", choices=("yes", "no", "none"), default="none")
    args = parser.parse_args()

    settlement_price = None
    if args.settlement != "none":
        settlement_price = Decimal("1") if args.settlement == "yes" else Decimal("0")

    result = run_entry_backtest(
        token_id=args.token_id,
        market_id=args.market_id,
        quotes=args.quote,
        quantity=args.quantity,
        limit_price=args.limit,
        entry_ts_ns=args.entry_ts_ns,
        fee_rate=args.fee_rate,
        settlement_price=settlement_price,
    )
    print(f"fills={len(result.fills)}")
    for fill in result.fills:
        print(
            f"  {fill.side} qty={fill.quantity} price={fill.price} fee={fill.commission}",
        )
    print(f"filled_quantity={result.filled_quantity}")
    print(f"average_price={result.average_price}")
    print(f"commission={result.commission}")
    if result.account_pnl is not None:
        print(f"account_pnl={result.account_pnl}")
    elif args.settlement != "none":
        won = args.settlement == "yes"
        print(f"redemption_pnl={result.redemption_pnl(won=won)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
