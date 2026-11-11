"""Validate the native Nautilus Polymarket fee model without live credentials.

The fee schedule mirrors the weather-market Gamma metadata (rate 0.05,
exponent 1, taker-only). A filled taker order is required because the fee model
reads ``order.liquidity_side``, which Nautilus sets through order events.
"""

from __future__ import annotations

import pytest
from nautilus_trader.adapters.polymarket import PolymarketFeeModel
from nautilus_trader.core import UUID4
from nautilus_trader.model import (
    AccountId,
    AssetClass,
    BinaryOption,
    ClientOrderId,
    Currency,
    InstrumentId,
    LiquiditySide,
    MarketOrder,
    OrderAccepted,
    OrderFilled,
    OrderSide,
    OrderSubmitted,
    OrderType,
    Price,
    Quantity,
    StrategyId,
    Symbol,
    TimeInForce,
    TradeId,
    TraderId,
    VenueOrderId,
)

from polyweather.models.economics import paper_fill_asks

TS = 1_700_000_000_000_000_000
FEE_RATE = 0.05


def _instrument() -> BinaryOption:
    return BinaryOption(
        instrument_id=InstrumentId.from_str("TEST.POLYMARKET"),
        raw_symbol=Symbol("TEST"),
        asset_class=AssetClass.ALTERNATIVE,
        currency=Currency.from_str("pUSD"),
        activation_ns=0,
        expiration_ns=1_900_000_000_000_000_000,
        price_precision=3,
        size_precision=6,
        price_increment=Price.from_str("0.001"),
        size_increment=Quantity.from_str("0.000001"),
        ts_event=TS,
        ts_init=TS,
        info={
            "fee_schedule": {
                "rate": str(FEE_RATE),
                "exponent": "1",
                "takerOnly": True,
                "rebateRate": "0.25",
            }
        },
    )


def _filled_taker_order(instrument: BinaryOption) -> MarketOrder:
    trader_id = TraderId.from_str("POLY-001")
    strategy_id = StrategyId.from_str("S-001")
    client_order_id = ClientOrderId.from_str("O-001")
    account_id = AccountId.from_str("POLY-001")
    venue_order_id = VenueOrderId.from_str("V-001")
    order = MarketOrder(
        trader_id=trader_id,
        strategy_id=strategy_id,
        instrument_id=instrument.id,
        client_order_id=client_order_id,
        order_side=OrderSide.BUY,
        quantity=Quantity.from_int(100),
        init_id=UUID4(),
        ts_init=TS,
        time_in_force=TimeInForce.IOC,
        reduce_only=False,
        quote_quantity=False,
    )
    order.apply(
        OrderSubmitted(
            trader_id=trader_id,
            strategy_id=strategy_id,
            instrument_id=instrument.id,
            client_order_id=client_order_id,
            account_id=account_id,
            event_id=UUID4(),
            ts_event=TS,
            ts_init=TS,
        )
    )
    order.apply(
        OrderAccepted(
            trader_id=trader_id,
            strategy_id=strategy_id,
            instrument_id=instrument.id,
            client_order_id=client_order_id,
            venue_order_id=venue_order_id,
            account_id=account_id,
            event_id=UUID4(),
            ts_event=TS,
            ts_init=TS,
            reconciliation=False,
        )
    )
    order.apply(
        OrderFilled(
            trader_id=trader_id,
            strategy_id=strategy_id,
            instrument_id=instrument.id,
            client_order_id=client_order_id,
            venue_order_id=venue_order_id,
            account_id=account_id,
            trade_id=TradeId.from_str("T-001"),
            order_side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            last_qty=Quantity.from_int(100),
            last_px=Price.from_str("0.5"),
            currency=instrument.currency,
            liquidity_side=LiquiditySide.TAKER,
            event_id=UUID4(),
            ts_event=TS,
            ts_init=TS,
            reconciliation=False,
        )
    )
    return order


@pytest.mark.parametrize(
    ("price", "expected_fee"),
    [("0.5", 1.25), ("0.1", 0.45), ("0.71", 1.0295)],
)
def test_native_fee_matches_documented_formula(price: str, expected_fee: float) -> None:
    instrument = _instrument()
    order = _filled_taker_order(instrument)
    commission = (
        PolymarketFeeModel()
        .get_commission(
            order,
            Quantity.from_int(100),
            Price.from_str(price),
            instrument,
        )
        .as_double()
    )
    assert commission == pytest.approx(expected_fee)


def test_native_fee_matches_paper_fill_for_multiple_levels() -> None:
    instrument = _instrument()
    order = _filled_taker_order(instrument)
    native = (
        PolymarketFeeModel()
        .get_commission(
            order,
            Quantity.from_int(100),
            Price.from_str("0.5"),
            instrument,
        )
        .as_double()
    )
    paper = paper_fill_asks(
        [(0.5, 100)],
        max_shares=100,
        max_price=0.5,
        min_order_size=1,
        fee_rate=FEE_RATE,
    )
    assert native == pytest.approx(paper.fee)
