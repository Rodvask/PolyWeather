from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from polyweather.data.clob import BookLevel, OrderBook
from scripts.forward_microstructure import (
    _decision_limit,
    _measure_book,
    _summarize_groups,
)


def _prediction() -> dict[str, object]:
    return {
        "run_id": 1,
        "as_of": datetime(2026, 11, 10, 22, 0, tzinfo=UTC),
        "model": "nowcast@15",
        "model_version": "nowcast-test",
        "lead_days": 1,
        "prediction_id": 10,
        "station_id": "polymarket_global:KSEA",
        "statistic": "highest",
        "event_id": "event-1",
        "market_id": "market-1",
        "yes_token": "token-1",
        "bracket_label": "54-55°F",
        "probability": 0.9,
        "probability_lcb": Decimal("0.60"),
        "target_date": date(2026, 11, 10),
    }


def _book(
    *,
    asks: tuple[tuple[str, str], ...] = (("0.50", "40"), ("0.60", "100"), ("0.70", "50")),
    bid: str = "0.40",
    observed_at: datetime | None = None,
) -> tuple[datetime, OrderBook]:
    timestamp = observed_at or datetime(2026, 11, 10, 23, 14, tzinfo=UTC)
    return (
        timestamp,
        OrderBook(
            token_id="token-1",
            market="market-1",
            bids=(BookLevel(price=Decimal(bid), size=Decimal("10")),),
            asks=tuple(
                BookLevel(price=Decimal(price), size=Decimal(size))
                for price, size in asks
            ),
            tick_size=Decimal("0.001"),
            min_order_size=Decimal("5"),
            neg_risk=False,
            timestamp=None,
        ),
    )


def _measure(book_row: tuple[datetime, OrderBook] | None, *, cutoff: datetime) -> dict:
    return _measure_book(
        prediction=_prediction(),
        cutoff=cutoff,
        book_row=book_row,
        max_book_age_seconds=300.0,
        max_shares=100.0,
        fee_rate=0.05,
    )


def test_decision_limit_floors_to_venue_tick() -> None:
    assert _decision_limit(Decimal("0.1234"), Decimal("0.001")) == Decimal("0.123")
    assert _decision_limit(Decimal("0"), Decimal("0.001")) == Decimal("0")
    assert _decision_limit(Decimal("0.5"), None) is None


def test_measure_book_reports_fill_levels_and_capacity() -> None:
    cutoff = datetime(2026, 11, 10, 23, 15, tzinfo=UTC)
    row = _measure(_book(), cutoff=cutoff)

    assert row["status"] == "ok"
    assert row["limit"] == 0.6
    assert row["best_ask"] == 0.5
    assert row["visible_depth_at_best"] == 40.0
    assert row["fill_shares"] == 100.0
    assert row["fill"]["average_price"] == 0.56
    assert row["fill"]["levels"] == 2
    assert [level["price"] for level in row["fill"]["fills"]] == [0.5, 0.6]
    assert [level["shares"] for level in row["fill"]["fills"]] == [40.0, 60.0]
    assert row["capacity_at_limit"] == 140.0
    assert row["capacity_at_limit_orderable"] is True
    assert row["capacity_10pct"] == 0.0
    assert row["capacity_25pct"] == 0.0
    assert row["capacity_orderable"] is False
    assert row["depth_within_1_tick_from_mid"] == 0.0
    assert row["depth_within_2_ticks_from_mid"] == 0.0
    assert row["depth_within_1_tick_from_best_ask"] == 40.0
    assert row["depth_within_2_ticks_from_best_ask"] == 40.0
    summary = _summarize_groups([row])[0]
    assert summary["capacity_at_limit"] == 140.0
    assert summary["capacity_10pct"] == 0.0
    assert summary["capacity_brackets"] == 0
    assert summary["fills"] == 1
    json.dumps(row, allow_nan=False)


def test_capacity_policy_uses_mid_band_and_visible_depth() -> None:
    cutoff = datetime(2026, 11, 10, 23, 15, tzinfo=UTC)
    row = _measure(
        _book(
            asks=(("0.500", "40"), ("0.501", "100"), ("0.502", "50")),
            bid="0.499",
        ),
        cutoff=cutoff,
    )

    assert row["mid"] == 0.4995
    assert row["visible_depth_total"] == 190.0
    assert row["capacity_at_limit"] == 190.0
    assert row["depth_within_1_tick_from_mid"] == 40.0
    assert row["depth_within_2_ticks_from_mid"] == 140.0
    assert row["depth_within_1_tick_from_best_ask"] == 140.0
    assert row["depth_within_2_ticks_from_best_ask"] == 190.0
    assert row["capacity_10pct"] == 19.0
    assert row["capacity_25pct"] == 47.5
    assert row["capacity_orderable"] is True


def test_measure_book_flags_stale_book_without_using_it_for_capacity() -> None:
    cutoff = datetime(2026, 11, 10, 23, 15, tzinfo=UTC)
    row = _measure(
        _book(observed_at=cutoff - timedelta(seconds=301)),
        cutoff=cutoff,
    )

    assert row["status"] == "stale"
    assert row["book_age_s"] == 301.0
    summary = _summarize_groups([row])[0]
    assert summary["capacity_at_limit"] == 0.0
    assert summary["capacity_10pct"] == 0.0
    assert summary["fills"] == 0
    assert summary["counts"] == {"stale": 1}


def test_stale_book_dominates_no_limit_status() -> None:
    cutoff = datetime(2026, 11, 10, 23, 15, tzinfo=UTC)
    prediction = _prediction()
    prediction["probability_lcb"] = Decimal("0")
    row = _measure_book(
        prediction=prediction,
        cutoff=cutoff,
        book_row=_book(observed_at=cutoff - timedelta(seconds=301)),
        max_book_age_seconds=300.0,
        max_shares=100.0,
        fee_rate=0.05,
    )

    assert row["status"] == "stale"
    assert row["limit"] == 0.0
    assert _summarize_groups([row])[0]["counts"] == {"stale": 1}


def test_measure_book_rejects_future_cutoff_without_using_book() -> None:
    cutoff = datetime(2026, 11, 11, 20, 15, tzinfo=UTC)
    now = datetime(2026, 11, 11, 16, 0, tzinfo=UTC)
    row = _measure_book(
        prediction=_prediction(),
        cutoff=cutoff,
        book_row=_book(),
        max_book_age_seconds=300.0,
        max_shares=100.0,
        fee_rate=0.05,
        now=now,
    )

    assert row["status"] == "future_cutoff"
    assert row["book_observed_at"] is None
    assert row["book_age_s"] is None
    assert row["capacity_at_limit"] == 0.0
    assert row["fill_shares"] is None
    assert _summarize_groups([row])[0]["counts"] == {"future_cutoff": 1}


def test_measure_book_reports_missing_and_below_minimum() -> None:
    cutoff = datetime(2026, 11, 10, 23, 15, tzinfo=UTC)
    assert _measure(None, cutoff=cutoff)["status"] == "missing"

    row = _measure(
        _book(asks=(("0.50", "3"),)),
        cutoff=cutoff,
    )
    assert row["status"] == "below_min_order"
    assert row["capacity_at_limit"] == 3.0
    assert row["capacity_10pct"] == 0.0
    assert row["capacity_orderable"] is False
    assert row["fill_shares"] is None
