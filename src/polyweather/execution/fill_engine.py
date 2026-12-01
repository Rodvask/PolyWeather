"""In-repo Polymarket fill and settlement engine for binary options.

This is deliberately narrower than a full event backtest:

* The matcher owns only the entry IOC, the taker fee, and the cash ledger.
  Quotes or L2 snapshots are supplied by the caller. Historical Polymarket L2
  snapshots only exist for recent observations, so research callers must state
  their data assumptions explicitly.
* Fees come from the shared :func:`polyweather.models.economics.paper_fill_asks`
  helper, so the backtest and the paper path cannot drift:
  ``fee = rate * shares * price * (1 - price)`` per fill.
* If the caller supplies the binary outcome as a settlement price, the position
  is settled through a close at that price. At 0/1 the close fee is zero,
  matching redemption, and the reported account PnL comes from the cash ledger.
  Without a settlement price no settlement is applied.

The harness is therefore a fill/fee/settlement integration check and a building
block for a later historical backtest, not a historical P&L simulator by itself.
It replaces the NautilusTrader backtest harness with deterministic pure Python.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from polyweather.execution.orders import (
    OrderSide as IntentSide,
)
from polyweather.execution.orders import (
    OrderType as IntentType,
)
from polyweather.execution.orders import (
    TimeInForce as IntentTimeInForce,
)
from polyweather.execution.strategy import OrderPlan
from polyweather.models.economics import paper_fill_asks

_BUY = "BUY"


@dataclass(frozen=True, slots=True)
class Quote:
    """One point-in-time top-of-book quote, with exchange nanoseconds."""

    ts_ns: int
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal

    def __post_init__(self) -> None:
        if self.ts_ns < 0:
            raise ValueError("ts_ns must be non-negative")
        for name, value in (("bid", self.bid), ("ask", self.ask)):
            if not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{name} must be in [0, 1]")
        if self.bid > self.ask:
            raise ValueError("bid must not exceed ask")
        if self.bid_size <= 0 or self.ask_size <= 0:
            raise ValueError("quote sizes must be positive")


@dataclass(frozen=True, slots=True)
class Level:
    """One L2 price level, with positive size."""

    price: Decimal
    size: Decimal

    def __post_init__(self) -> None:
        if not Decimal("0") < self.price <= Decimal("1"):
            raise ValueError("level price must be in (0, 1]")
        if self.size <= 0:
            raise ValueError("level size must be positive")


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    """A full top-N book at one exchange timestamp."""

    ts_ns: int
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]

    def __post_init__(self) -> None:
        if self.ts_ns < 0:
            raise ValueError("ts_ns must be non-negative")
        if not self.bids and not self.asks:
            raise ValueError("book snapshot must have at least one side")
        if self.bids and self.asks:
            best_bid = max(level.price for level in self.bids)
            best_ask = min(level.price for level in self.asks)
            if best_bid >= best_ask:
                raise ValueError("book snapshot is crossed")


@dataclass(frozen=True, slots=True)
class Fill:
    ts_ns: int
    side: str
    price: Decimal
    quantity: Decimal
    commission: Decimal

    @property
    def notional(self) -> Decimal:
        return self.price * self.quantity


@dataclass(frozen=True, slots=True)
class EntryBacktest:
    """Result of one IOC buy at the first input at/after ``entry_ts_ns``."""

    fills: tuple[Fill, ...]
    account_pnl: Decimal | None = None

    @property
    def filled_quantity(self) -> Decimal:
        return sum((fill.quantity for fill in self.fills), Decimal("0"))

    @property
    def average_price(self) -> Decimal:
        quantity = self.filled_quantity
        if quantity == 0:
            return Decimal("0")
        return sum((fill.notional for fill in self.fills), Decimal("0")) / quantity

    @property
    def commission(self) -> Decimal:
        return sum((fill.commission for fill in self.fills), Decimal("0"))

    @property
    def cost(self) -> Decimal:
        return sum((fill.notional for fill in self.fills), Decimal("0")) + self.commission

    def redemption_pnl(self, *, won: bool) -> Decimal:
        """External redemption PnL for a buy-only position, excluding close fees.

        Prefer :attr:`account_pnl` when a settlement price was supplied: that
        value comes from the cash ledger and includes the entry commission.
        """
        payoff = self.filled_quantity if won else Decimal("0")
        return payoff - self.cost


def _validate_order(
    *,
    quantity: Decimal,
    limit_price: Decimal,
    fee_rate: Decimal,
    starting_balance: Decimal,
    settlement_price: Decimal | None,
) -> None:
    if not quantity > 0:
        raise ValueError("quantity must be positive")
    if not 0 < limit_price <= 1:
        raise ValueError("limit_price must be in (0, 1]")
    if fee_rate < 0:
        raise ValueError("fee_rate must be non-negative")
    if starting_balance <= 0:
        raise ValueError("starting_balance must be positive")
    if settlement_price is not None and not 0 <= settlement_price <= 1:
        raise ValueError("settlement_price must be in [0, 1]")


def _taker_fee(*, quantity: Decimal, price: Decimal, fee_rate: Decimal) -> Decimal:
    """Taker fee for one fill, using the shared paper fill helper.

    At 0/1 the documented formula is already zero, so no fill walk is needed.
    """
    if quantity <= 0 or not Decimal("0") < price < Decimal("1"):
        return Decimal("0")
    paper = paper_fill_asks(
        [(float(price), float(quantity))],
        max_shares=float(quantity),
        max_price=float(price),
        fee_rate=float(fee_rate),
    )
    if paper is None:
        return Decimal("0")
    return Decimal(str(paper.fee))


def _match_asks(
    *,
    asks: Iterable[tuple[Decimal, Decimal]],
    quantity: Decimal,
    limit_price: Decimal,
    fee_rate: Decimal,
    ts_ns: int,
) -> tuple[Fill, ...]:
    """Walk ask levels for one IOC buy, capped by size and limit price.

    ``paper_fill_asks`` owns the level walk and the per-level fee, so the engine
    charges exactly ``fee_rate * shares * price * (1 - price)`` per fill.
    """
    ladder = tuple((float(price), float(size)) for price, size in asks)
    paper = paper_fill_asks(
        ladder,
        max_shares=float(quantity),
        max_price=float(limit_price),
        fee_rate=float(fee_rate),
    )
    if paper is None:
        return ()
    return tuple(
        Fill(
            ts_ns=ts_ns,
            side=_BUY,
            price=Decimal(str(level.price)),
            quantity=Decimal(str(level.shares)),
            commission=Decimal(str(level.fee)),
        )
        for level in paper.fills
    )


def _account_pnl(
    *,
    fills: Iterable[Fill],
    settlement_price: Decimal | None,
    fee_rate: Decimal,
    starting_balance: Decimal,
) -> Decimal | None:
    """Cash-ledger PnL: entry cost out, settlement close in.

    The engine only produces BUY entry fills, so every fill pays cash out.
    """
    if settlement_price is None:
        return None
    collected = tuple(fills)
    cash = starting_balance
    for fill in collected:
        cash -= fill.notional + fill.commission
    settle_quantity = sum((fill.quantity for fill in collected), Decimal("0"))
    if settle_quantity > 0:
        cash += settle_quantity * settlement_price - _taker_fee(
            quantity=settle_quantity,
            price=settlement_price,
            fee_rate=fee_rate,
        )
    return cash - starting_balance


def run_entry_backtest(
    *,
    token_id: str,
    market_id: str,
    quotes: Iterable[Quote],
    quantity: Decimal,
    limit_price: Decimal,
    entry_ts_ns: int | None = None,
    fee_rate: Decimal = Decimal("0.05"),
    starting_balance: Decimal = Decimal("1000"),
    description: str = "",
    settlement_price: Decimal | None = None,
) -> EntryBacktest:
    """Run one IOC BUY against L1 quotes and return its fills.

    ``limit_price`` is the maximum price paid. The order is evaluated only at
    the first quote at or after ``entry_ts_ns``; later quotes are ignored. This
    matches a single point-in-time paper decision rather than a resting order.
    """
    _validate_order(
        quantity=quantity,
        limit_price=limit_price,
        fee_rate=fee_rate,
        starting_balance=starting_balance,
        settlement_price=settlement_price,
    )
    quote_list = sorted(quotes, key=lambda item: item.ts_ns)
    if not quote_list:
        raise ValueError("at least one quote is required")
    if any(
        left.ts_ns == right.ts_ns for left, right in zip(quote_list, quote_list[1:], strict=False)
    ):
        raise ValueError("quotes must have distinct timestamps")
    entry_ns = quote_list[0].ts_ns if entry_ts_ns is None else entry_ts_ns
    if entry_ns > quote_list[-1].ts_ns:
        raise ValueError("entry_ts_ns is after the last quote")

    entry = next(quote for quote in quote_list if quote.ts_ns >= entry_ns)
    fills = _match_asks(
        asks=[(entry.ask, entry.ask_size)],
        quantity=quantity,
        limit_price=limit_price,
        fee_rate=fee_rate,
        ts_ns=entry.ts_ns,
    )
    return EntryBacktest(
        fills=fills,
        account_pnl=_account_pnl(
            fills=fills,
            settlement_price=settlement_price,
            fee_rate=fee_rate,
            starting_balance=starting_balance,
        ),
    )


def run_l2_entry_backtest(
    *,
    token_id: str,
    market_id: str,
    books: Iterable[BookSnapshot],
    quantity: Decimal,
    limit_price: Decimal,
    entry_ts_ns: int | None = None,
    fee_rate: Decimal = Decimal("0.05"),
    starting_balance: Decimal = Decimal("1000"),
    description: str = "",
    settlement_price: Decimal | None = None,
) -> EntryBacktest:
    """Run one IOC BUY against full L2 snapshots and return its fills.

    Each snapshot is a complete book reset, so the engine can walk ask depth for
    the requested size without inheriting levels from an earlier snapshot. The
    order is evaluated only at the first snapshot at/after ``entry_ts_ns``;
    later snapshots are irrelevant because the order is already IOC-complete.
    """
    _validate_order(
        quantity=quantity,
        limit_price=limit_price,
        fee_rate=fee_rate,
        starting_balance=starting_balance,
        settlement_price=settlement_price,
    )
    book_list = sorted(books, key=lambda item: item.ts_ns)
    if not book_list:
        raise ValueError("at least one book snapshot is required")
    if any(
        left.ts_ns == right.ts_ns for left, right in zip(book_list, book_list[1:], strict=False)
    ):
        raise ValueError("book snapshots must have distinct timestamps")
    entry_ns = book_list[0].ts_ns if entry_ts_ns is None else entry_ts_ns
    if entry_ns > book_list[-1].ts_ns:
        raise ValueError("entry_ts_ns is after the last book snapshot")

    entry = next(book for book in book_list if book.ts_ns >= entry_ns)
    fills = _match_asks(
        asks=[(level.price, level.size) for level in entry.asks],
        quantity=quantity,
        limit_price=limit_price,
        fee_rate=fee_rate,
        ts_ns=entry.ts_ns,
    )
    return EntryBacktest(
        fills=fills,
        account_pnl=_account_pnl(
            fills=fills,
            settlement_price=settlement_price,
            fee_rate=fee_rate,
            starting_balance=starting_balance,
        ),
    )


def run_plan_backtest(
    *,
    plan: OrderPlan,
    quotes: Iterable[Quote],
    entry_ts_ns: int | None = None,
    settlement_price: Decimal | None = None,
    fee_rate: Decimal = Decimal("0.05"),
    starting_balance: Decimal = Decimal("1000"),
) -> EntryBacktest:
    """Run a shared ``OrderPlan`` through the engine without reinterpreting it.

    Only BUY LIMIT IOC intents are supported, matching the current paper/live
    contract. The plan's limit and quantity are used unchanged; this prevents
    the backtest from silently diverging from the strategy gate.
    """
    intent = plan.intent
    if intent.side is not IntentSide.BUY:
        raise ValueError("only BUY plans are supported")
    if intent.order_type is not IntentType.LIMIT:
        raise ValueError("only LIMIT plans are supported")
    if intent.time_in_force is not IntentTimeInForce.IOC:
        raise ValueError("only IOC plans are supported")
    return run_entry_backtest(
        token_id=plan.token_id,
        market_id=plan.market_id,
        quotes=quotes,
        quantity=Decimal(str(intent.quantity)),
        limit_price=Decimal(str(intent.limit_price)),
        entry_ts_ns=entry_ts_ns,
        fee_rate=fee_rate,
        starting_balance=starting_balance,
        description=plan.bracket_label,
        settlement_price=settlement_price,
    )
