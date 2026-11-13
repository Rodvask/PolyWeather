from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from polyweather.domain.shadow import ShadowPnl, ShadowPosition
from polyweather.ops.shadow_marks import mark_state, summarize_shadow_marks

AS_OF = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)


def _position(
    *,
    notional: float,
    fee: float,
    shares: float,
    mark_bid: float | None,
    age_seconds: int | None,
) -> ShadowPosition:
    return ShadowPosition(
        target_date=date(2026, 11, 11),
        station_id="KLAX",
        statistic="highest",
        event_id="event-a",
        notional=notional,
        decision_id=1,
        token_id="yes-token",
        shares=shares,
        fee=fee,
        mark_bid=mark_bid,
        mark_observed_at=(
            None if age_seconds is None else AS_OF - timedelta(seconds=age_seconds)
        ),
    )


def test_summarize_marks_separates_fresh_stale_and_unpriced() -> None:
    positions = [
        _position(notional=30.0, fee=1.0, shares=100.0, mark_bid=0.4, age_seconds=60),
        _position(notional=20.0, fee=0.5, shares=40.0, mark_bid=0.5, age_seconds=7200),
        _position(notional=10.0, fee=0.2, shares=20.0, mark_bid=None, age_seconds=None),
    ]

    summary = summarize_shadow_marks(
        positions,
        [ShadowPnl(settled_at=AS_OF - timedelta(days=1), pnl=5.0)],
        as_of=AS_OF,
        max_book_age_seconds=3600,
    )

    assert summary.open_positions == 3
    assert summary.priced_positions == 2
    assert summary.marked_positions == 1
    assert summary.stale_positions == 1
    assert summary.unpriced_positions == 1
    assert summary.cost == pytest.approx(60.0)
    assert summary.fees == pytest.approx(1.7)
    assert summary.marked_cost == pytest.approx(30.0)
    assert summary.marked_fees == pytest.approx(1.0)
    assert summary.market_value == pytest.approx(40.0)
    assert summary.unrealized_pnl == pytest.approx(9.0)
    assert summary.market_value - summary.marked_cost - summary.marked_fees == pytest.approx(
        summary.unrealized_pnl,
    )
    assert summary.realized_pnl == pytest.approx(5.0)
    assert summary.oldest_mark == AS_OF - timedelta(seconds=7200)
    assert summary.newest_mark == AS_OF - timedelta(seconds=60)


def test_mark_state_classifies_fresh_stale_and_unpriced() -> None:
    fresh = _position(
        notional=10.0,
        fee=0.2,
        shares=20.0,
        mark_bid=0.4,
        age_seconds=60,
    )
    stale = _position(
        notional=10.0,
        fee=0.2,
        shares=20.0,
        mark_bid=0.4,
        age_seconds=7200,
    )
    unpriced = _position(
        notional=10.0,
        fee=0.2,
        shares=20.0,
        mark_bid=None,
        age_seconds=None,
    )

    assert mark_state(fresh, as_of=AS_OF, max_book_age_seconds=3600) == "fresh"
    assert mark_state(stale, as_of=AS_OF, max_book_age_seconds=3600) == "stale"
    assert mark_state(unpriced, as_of=AS_OF, max_book_age_seconds=3600) == "unpriced"


def test_missing_mark_is_not_zero() -> None:
    position = _position(
        notional=10.0,
        fee=0.2,
        shares=20.0,
        mark_bid=None,
        age_seconds=None,
    )

    assert position.marked_value is None
    assert position.unrealized_pnl is None


def test_summarize_marks_rejects_naive_time_and_nonpositive_age() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        summarize_shadow_marks([], [], as_of=datetime(2026, 11, 11))
    with pytest.raises(ValueError, match="max_book_age_seconds"):
        summarize_shadow_marks([], [], as_of=AS_OF, max_book_age_seconds=0)


def test_summarize_marks_rejects_future_mark() -> None:
    position = _position(
        notional=10.0,
        fee=0.2,
        shares=20.0,
        mark_bid=0.4,
        age_seconds=-1,
    )

    with pytest.raises(ValueError, match="after as_of"):
        summarize_shadow_marks([position], [], as_of=AS_OF)
