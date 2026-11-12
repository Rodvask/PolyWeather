"""Aggregate post-fill markouts for shadow BUY decisions.

A markout compares the simulated entry price with the quote some time later.
It is a selection-adverse metric: a positive value means the YES price rose
after the fill; a negative value means the fill was followed by a worse price.
Fees are charged per share on the net executable-bid markout. This uses the
recorded entry fee only; a future exit fee is not modeled.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from statistics import median


@dataclass(frozen=True, slots=True)
class MarkoutRow:
    decision_id: int
    run_id: int
    station_id: str
    target_date: date
    horizon_minutes: int
    fill_price: Decimal
    fee_per_share: Decimal
    entry_at: datetime
    quote_at: datetime
    bid: Decimal | None
    ask: Decimal | None
    entry_best_ask: Decimal | None = None

    def mid(self) -> Decimal | None:
        if self.bid is None or self.ask is None:
            return None
        return (self.bid + self.ask) / 2

    def entry_slippage(self) -> Decimal | None:
        """Fill average minus the contemporaneous best ask.

        A positive value is entry slippage from walking the ask ladder; it is
        not adverse selection after the fill. ``None`` when the entry ask was
        not recorded.
        """
        if self.entry_best_ask is None:
            return None
        return self.fill_price - self.entry_best_ask

    def gross_mid(self) -> Decimal | None:
        mid = self.mid()
        return None if mid is None else mid - self.fill_price

    def net_bid(self) -> Decimal | None:
        """Mark at the bid after the recorded entry fee; no exit fee."""
        if self.bid is None:
            return None
        return self.bid - self.fill_price - self.fee_per_share

    def return_bps(self) -> Decimal | None:
        net = self.net_bid()
        if net is None or self.fill_price <= 0:
            return None
        return net / self.fill_price * 10000

    @property
    def quote_lag_s(self) -> float:
        return (self.quote_at - self.entry_at).total_seconds()


def _mean(values: list[Decimal]) -> Decimal | None:
    return sum(values, Decimal(0)) / len(values) if values else None


def _summary(rows: list[MarkoutRow]) -> dict[str, object]:
    mid_values = [value for row in rows if (value := row.gross_mid()) is not None]
    bid_values = [value for row in rows if (value := row.net_bid()) is not None]
    bps_values = [value for row in rows if (value := row.return_bps()) is not None]
    slippage_values = [
        value for row in rows if (value := row.entry_slippage()) is not None
    ]
    net_mean = _mean(bid_values)
    bps_mean = _mean(bps_values)
    return {
        "n": len(rows),
        "mid_n": len(mid_values),
        "bid_n": len(bid_values),
        "slippage_n": len(slippage_values),
        "mean_gross_mid": float(_mean(mid_values)) if mid_values else None,
        "median_gross_mid": float(median(mid_values)) if mid_values else None,
        "mean_net_bid": float(net_mean) if net_mean is not None else None,
        "median_net_bid": float(median(bid_values)) if bid_values else None,
        "mean_return_bps": float(bps_mean) if bps_mean is not None else None,
        "mean_entry_slippage": (
            float(_mean(slippage_values)) if slippage_values else None
        ),
        "max_entry_slippage": (
            float(max(slippage_values)) if slippage_values else None
        ),
        "swept_entry_n": sum(
            1 for value in slippage_values if value > Decimal("0.001")
        ),
        "win_rate": (
            sum(1 for value in bid_values if value > 0) / len(bid_values)
            if bid_values
            else None
        ),
        "avg_quote_lag_s": (
            sum(row.quote_lag_s for row in rows) / len(rows) if rows else None
        ),
    }


def summarize_markouts(rows: Iterable[MarkoutRow]) -> dict[str, object]:
    """Group markouts by horizon and station; all values are read-only."""
    row_list = list(rows)
    by_horizon: dict[int, list[MarkoutRow]] = defaultdict(list)
    by_station: dict[str, dict[int, list[MarkoutRow]]] = defaultdict(
        lambda: defaultdict(list),
    )
    for row in row_list:
        by_horizon[row.horizon_minutes].append(row)
        by_station[row.station_id][row.horizon_minutes].append(row)
    return {
        "decisions": len({row.decision_id for row in row_list}),
        "markout_rows": len(row_list),
        "by_horizon": {
            str(horizon): _summary(group)
            for horizon, group in sorted(by_horizon.items())
        },
        "by_station": {
            station: {
                str(horizon): _summary(group)
                for horizon, group in sorted(by_horizon_rows.items())
            }
            for station, by_horizon_rows in sorted(by_station.items())
        },
    }
