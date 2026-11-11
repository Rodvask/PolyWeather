"""NautilusTrader entry-fill harness for Polymarket binary options.

This is deliberately narrower than a full event backtest:

* Nautilus owns the order lifecycle, matching, cash accounting, and the native
  `PolymarketFeeModel` fill.
* Quotes or L2 snapshots are supplied by the caller. Historical Polymarket L2
  snapshots only exist for recent observations, so research callers must state
  their data assumptions explicitly.
* If the caller supplies the binary outcome as a settlement price, Nautilus
  receives an ``InstrumentClose(CONTRACT_EXPIRED)`` and flattens the position
  through its own expiration order. The close fee is zero at 0/1, matching
  redemption, and the reported account PnL comes from the engine cash ledger.
  Without a settlement price no close event is added.

The harness is therefore a fill/fee/settlement integration check and a building
block for a later historical backtest, not a historical P&L simulator by itself.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from nautilus_trader.adapters.polymarket import PolymarketFeeModel
from nautilus_trader.backtest import (
    BacktestEngine,
    BacktestEngineConfig,
)
from nautilus_trader.common import LoggerConfig, LogLevel
from nautilus_trader.model import (
    AccountId,
    AccountType,
    AssetClass,
    BinaryOption,
    BookAction,
    BookOrder,
    BookType,
    Currency,
    InstrumentClose,
    InstrumentCloseType,
    InstrumentId,
    Money,
    OmsType,
    OrderBookDelta,
    OrderBookDeltas,
    OrderSide,
    Price,
    Quantity,
    QuoteTick,
    RecordFlag,
    StrategyId,
    Symbol,
    TimeInForce,
    TraderId,
    Venue,
)
from nautilus_trader.trading import Strategy, StrategyConfig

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

PUSD = Currency.from_str("pUSD")
POLYMARKET = Venue("POLYMARKET")
DEFAULT_TRADER_ID = "POLY-BACKTEST-001"
DEFAULT_STRATEGY_ID = "NAUTILUS-FILL-001"
_ACCOUNT_ID = AccountId.from_str("POLYMARKET-001")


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

        Prefer :attr:`account_pnl` when Nautilus was given a settlement price:
        that value comes from the engine's cash ledger and includes the entry
        commission.
        """
        payoff = self.filled_quantity if won else Decimal("0")
        return payoff - self.cost


class _BuyOnce(Strategy):
    def __init__(self) -> None:
        super().__init__(StrategyConfig(strategy_id=StrategyId(DEFAULT_STRATEGY_ID)))
        self._instrument_id: InstrumentId | None = None
        self._quantity: Quantity | None = None
        self._limit_price: Price | None = None
        self._entry_ts_ns = 0
        self._fills: list[Fill] = []
        self._book_type: BookType | None = None
        self._submitted = False

    def configure(
        self,
        instrument_id: InstrumentId,
        quantity: Quantity,
        limit_price: Price,
        entry_ts_ns: int,
        fills: list[Fill],
        *,
        book_type: BookType | None = None,
    ) -> None:
        self._instrument_id = instrument_id
        self._quantity = quantity
        self._limit_price = limit_price
        self._entry_ts_ns = entry_ts_ns
        self._fills = fills
        self._book_type = book_type

    def on_start(self) -> None:
        if self._instrument_id is None:
            raise RuntimeError("strategy was not configured")
        if self._book_type is None:
            self.subscribe_quotes(self._instrument_id)
        else:
            self.subscribe_book_deltas(self._instrument_id, self._book_type)

    def on_quote(self, quote: QuoteTick) -> None:
        self._submit_at(quote.ts_event)

    def on_book_deltas(self, deltas: OrderBookDeltas) -> None:
        self._submit_at(deltas.ts_event)

    def _submit_at(self, ts_event: int) -> None:
        if self._submitted or ts_event < self._entry_ts_ns:
            return
        if self._instrument_id is None or self._quantity is None or self._limit_price is None:
            raise RuntimeError("strategy was not configured")
        self._submitted = True
        self.submit_order(
            self.order_factory.limit(
                instrument_id=self._instrument_id,
                order_side=OrderSide.BUY,
                quantity=self._quantity,
                price=self._limit_price,
                time_in_force=TimeInForce.IOC,
            ),
        )

    def on_order_filled(self, event: object) -> None:
        # Expiration creates a strategy-owned SELL to flatten the position; it
        # is settlement, not another entry, and must not inflate entry cost.
        if event.order_side != OrderSide.BUY:
            return
        self._fills.append(
            Fill(
                ts_ns=int(event.ts_event),
                side=str(event.order_side),
                price=Decimal(str(event.last_px.as_double())),
                quantity=Decimal(str(event.last_qty.as_double())),
                commission=Decimal(str(event.commission.as_double())),
            ),
        )


def _decimal_to_price(value: Decimal) -> Price:
    return Price.from_str(f"{value:.3f}")


def _decimal_to_quantity(value: Decimal) -> Quantity:
    return Quantity.from_str(f"{value:.6f}")


def _binary_option(
    *,
    token_id: str,
    market_id: str,
    description: str,
    fee_rate: Decimal,
    activation_ns: int,
    expiration_ns: int,
) -> BinaryOption:
    return BinaryOption(
        instrument_id=InstrumentId.from_str(f"{token_id}.POLYMARKET"),
        raw_symbol=Symbol(token_id),
        asset_class=AssetClass.ALTERNATIVE,
        currency=PUSD,
        activation_ns=activation_ns,
        expiration_ns=expiration_ns,
        price_precision=3,
        size_precision=6,
        price_increment=Price.from_str("0.001"),
        size_increment=Quantity.from_str("0.000001"),
        ts_event=activation_ns,
        ts_init=activation_ns,
        info={
            "market_id": market_id,
            "description": description,
            "fee_schedule": {
                "rate": str(fee_rate),
                "exponent": "1",
                "takerOnly": True,
                "rebateRate": "0.25",
            },
        },
    )


def _run_engine(
    *,
    instrument: BinaryOption,
    strategy: _BuyOnce,
    data: list[object],
    start_ns: int,
    end_ns: int,
    book_type: BookType,
    starting_balance: Decimal,
    settlement_price: Decimal | None,
) -> Decimal | None:
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId(DEFAULT_TRADER_ID),
            logging=LoggerConfig(
                stdout_level=LogLevel.ERROR,
                bypass_logging=True,
                print_config=False,
            ),
        ),
    )
    account_pnl: Decimal | None = None
    try:
        engine.add_venue(
            venue=POLYMARKET,
            oms_type=OmsType.NETTING,
            account_type=AccountType.CASH,
            starting_balances=[Money(float(starting_balance), PUSD)],
            base_currency=PUSD,
            book_type=book_type,
            fee_model=PolymarketFeeModel(),
        )
        engine.add_instrument(instrument)
        engine.add_strategy(strategy)
        engine.add_data(data)
        engine.run(start=start_ns - 1, end=end_ns + 1)
        if settlement_price is not None:
            account = engine.cache.account(_ACCOUNT_ID)
            account_pnl = Decimal(str(account.balance_total(PUSD).as_double())) - starting_balance
    finally:
        engine.dispose()
    return account_pnl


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

    settlement_ts_ns = quote_list[-1].ts_ns + 1_000_000_000
    expiration_ns = settlement_ts_ns if settlement_price is not None else quote_list[-1].ts_ns + 1
    instrument = _binary_option(
        token_id=token_id,
        market_id=market_id,
        description=description,
        fee_rate=fee_rate,
        activation_ns=quote_list[0].ts_ns,
        expiration_ns=expiration_ns,
    )
    fills: list[Fill] = []
    strategy = _BuyOnce()
    strategy.configure(
        instrument.id,
        _decimal_to_quantity(quantity),
        _decimal_to_price(limit_price),
        entry_ns,
        fills,
    )
    data: list[object] = [
        QuoteTick(
            instrument_id=instrument.id,
            bid_price=_decimal_to_price(quote.bid),
            ask_price=_decimal_to_price(quote.ask),
            bid_size=_decimal_to_quantity(quote.bid_size),
            ask_size=_decimal_to_quantity(quote.ask_size),
            ts_event=quote.ts_ns,
            ts_init=quote.ts_ns,
        )
        for quote in quote_list
    ]
    if settlement_price is not None:
        data.append(
            InstrumentClose(
                instrument_id=instrument.id,
                close_price=_decimal_to_price(settlement_price),
                close_type=InstrumentCloseType.CONTRACT_EXPIRED,
                ts_event=settlement_ts_ns,
                ts_init=settlement_ts_ns,
            ),
        )
    account_pnl = _run_engine(
        instrument=instrument,
        strategy=strategy,
        data=data,
        start_ns=quote_list[0].ts_ns,
        end_ns=settlement_ts_ns,
        book_type=BookType.L1_MBP,
        starting_balance=starting_balance,
        settlement_price=settlement_price,
    )
    return EntryBacktest(fills=tuple(fills), account_pnl=account_pnl)


def _book_deltas(
    instrument_id: InstrumentId,
    book: BookSnapshot,
    sequence: int,
) -> tuple[OrderBookDeltas, int]:
    ts = book.ts_ns
    flags = RecordFlag.F_SNAPSHOT.value
    clear_order = BookOrder(
        OrderSide.BUY,
        Price.from_str("0.001"),
        Quantity.from_str("0.000001"),
        0,
    )
    deltas = [
        OrderBookDelta(
            instrument_id,
            BookAction.CLEAR,
            clear_order,
            flags,
            sequence,
            ts,
            ts,
        ),
    ]
    sequence += 1
    for level in sorted(book.bids, key=lambda item: item.price, reverse=True):
        deltas.append(
            OrderBookDelta(
                instrument_id,
                BookAction.ADD,
                BookOrder(
                    OrderSide.BUY,
                    _decimal_to_price(level.price),
                    _decimal_to_quantity(level.size),
                    sequence,
                ),
                flags,
                sequence,
                ts,
                ts,
            ),
        )
        sequence += 1
    for level in sorted(book.asks, key=lambda item: item.price):
        deltas.append(
            OrderBookDelta(
                instrument_id,
                BookAction.ADD,
                BookOrder(
                    OrderSide.SELL,
                    _decimal_to_price(level.price),
                    _decimal_to_quantity(level.size),
                    sequence,
                ),
                flags,
                sequence,
                ts,
                ts,
            ),
        )
        sequence += 1
    return OrderBookDeltas(instrument_id, deltas), sequence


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

    Each snapshot is a complete book reset (clear + add levels), so the engine
    can walk ask depth for the requested size. The order is evaluated only at
    the first snapshot at/after ``entry_ts_ns``; later snapshots still update
    the book but the order is already IOC-complete.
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

    settlement_ts_ns = book_list[-1].ts_ns + 1_000_000_000
    expiration_ns = settlement_ts_ns if settlement_price is not None else book_list[-1].ts_ns + 1
    instrument = _binary_option(
        token_id=token_id,
        market_id=market_id,
        description=description,
        fee_rate=fee_rate,
        activation_ns=book_list[0].ts_ns,
        expiration_ns=expiration_ns,
    )
    fills: list[Fill] = []
    strategy = _BuyOnce()
    strategy.configure(
        instrument.id,
        _decimal_to_quantity(quantity),
        _decimal_to_price(limit_price),
        entry_ns,
        fills,
        book_type=BookType.L2_MBP,
    )
    data: list[object] = []
    sequence = 0
    for book in book_list:
        deltas, sequence = _book_deltas(instrument.id, book, sequence)
        data.append(deltas)
    if settlement_price is not None:
        data.append(
            InstrumentClose(
                instrument_id=instrument.id,
                close_price=_decimal_to_price(settlement_price),
                close_type=InstrumentCloseType.CONTRACT_EXPIRED,
                ts_event=settlement_ts_ns,
                ts_init=settlement_ts_ns,
            ),
        )
    account_pnl = _run_engine(
        instrument=instrument,
        strategy=strategy,
        data=data,
        start_ns=book_list[0].ts_ns,
        end_ns=settlement_ts_ns,
        book_type=BookType.L2_MBP,
        starting_balance=starting_balance,
        settlement_price=settlement_price,
    )
    return EntryBacktest(fills=tuple(fills), account_pnl=account_pnl)


def run_plan_backtest(
    *,
    plan: OrderPlan,
    quotes: Iterable[Quote],
    entry_ts_ns: int | None = None,
    settlement_price: Decimal | None = None,
    fee_rate: Decimal = Decimal("0.05"),
    starting_balance: Decimal = Decimal("1000"),
) -> EntryBacktest:
    """Run a shared ``OrderPlan`` through Nautilus without reinterpreting it.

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
