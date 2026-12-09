"""Order executors: paper fills against the fetched book, live via the CLOB SDK.

Both receive the same :class:`~polyweather.engine.decide.Action`. Paper fills
exactly the levels the decision walked (taker, immediate). Live sends a
fill-and-kill market order bounded by the action's limit price, so the
exchange can only fill at that price or better; whatever does not match is
cancelled, never left resting.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Any, Protocol

from polyweather.engine.decide import BUY, Action, fee_per_share

LOG = logging.getLogger("polyweather.engine.execution")


@dataclass(frozen=True, slots=True)
class ExecResult:
    status: str
    filled_shares: float
    avg_price: float | None
    fee: float
    exchange_order_id: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class Executor(Protocol):
    mode: str

    def execute(self, action: Action, fee_rate: float) -> ExecResult: ...


class PaperExecutor:
    mode = "paper"

    def execute(self, action: Action, fee_rate: float) -> ExecResult:
        fill = action.expected
        if fill.shares <= 0.0:
            return ExecResult(status="unfilled", filled_shares=0.0, avg_price=None, fee=0.0)
        return ExecResult(
            status="filled" if fill.shares >= action.shares else "partial",
            filled_shares=fill.shares,
            avg_price=fill.avg_price,
            fee=fill.fee,
        )


def _cents_down(value: float) -> str:
    return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))


@dataclass(frozen=True, slots=True)
class WalletPosition:
    token_id: str
    condition_id: str
    shares: float
    redeemable: bool


class LiveExecutor:
    """Polymarket CLOB execution through the official ``polymarket-client`` SDK."""

    mode = "live"

    def __init__(self, *, private_key: str, wallet: str | None) -> None:
        try:
            from polymarket import SecureClient
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise RuntimeError("live mode needs the 'live' extra: pip install .[live]") from exc
        self._client = SecureClient.create(private_key=private_key, wallet=wallet)

    def close(self) -> None:
        self._client.close()

    def execute(self, action: Action, fee_rate: float) -> ExecResult:
        from polymarket import PolymarketError

        token = action.contract.token_id
        try:
            if action.action == BUY:
                response = self._client.place_market_order(
                    asset_id=token,
                    side="BUY",
                    amount=_cents_down(action.expected.notional),
                    max_price=str(action.limit_price),
                    order_type="FAK",
                )
            else:
                response = self._client.place_market_order(
                    asset_id=token,
                    side="SELL",
                    shares=str(action.shares),
                    min_price=str(action.limit_price),
                    order_type="FAK",
                )
        except PolymarketError as exc:
            LOG.warning("live order failed for %s: %s", token, exc)
            return ExecResult(
                status="error",
                filled_shares=0.0,
                avg_price=None,
                fee=0.0,
                detail={"error": f"{type(exc).__name__}: {exc}"},
            )
        if not response.ok:
            return ExecResult(
                status="rejected",
                filled_shares=0.0,
                avg_price=None,
                fee=0.0,
                detail={"code": str(response.code), "message": str(response.message)},
            )
        # BUY makes USD and takes shares; SELL makes shares and takes USD.
        making = float(response.making_amount)
        taking = float(response.taking_amount)
        shares, usd = (taking, making) if action.action == BUY else (making, taking)
        detail = {
            "status": response.status,
            "trade_ids": list(response.trade_ids),
            "tx": [str(tx) for tx in response.transactions_hashes],
        }
        if shares <= 0.0:
            return ExecResult(
                status="unfilled",
                filled_shares=0.0,
                avg_price=None,
                fee=0.0,
                exchange_order_id=str(response.order_id),
                detail=detail,
            )
        avg = usd / shares
        return ExecResult(
            status="filled" if shares + 1e-6 >= action.shares else "partial",
            filled_shares=shares,
            avg_price=avg,
            fee=shares * fee_per_share(avg, fee_rate),
            exchange_order_id=str(response.order_id),
            detail=detail,
        )

    def cash_balance(self) -> float:
        balance = self._client.get_balance_allowance(asset_type="COLLATERAL")
        return balance.balance / 1_000_000

    def wallet_positions(self) -> list[WalletPosition]:
        positions: list[WalletPosition] = []
        for status in ("OPEN", "REDEEMABLE"):
            for item in self._client.list_positions(status=status).iter_items():
                positions.append(
                    WalletPosition(
                        token_id=str(item.asset_id),
                        condition_id=str(item.condition_id),
                        shares=float(item.current_size),
                        redeemable=bool(item.redeemable),
                    )
                )
        return positions

    def redeem(self, condition_id: str) -> str:
        handle = self._client.redeem_positions(condition_id=condition_id)
        return str(handle.wait())
