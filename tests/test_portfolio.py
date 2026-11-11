from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from polyweather.domain.shadow import ShadowPnl, ShadowPosition
from polyweather.execution import build_paper_portfolio


def test_paper_portfolio_aggregates_open_exposure_and_realized_pnl() -> None:
    as_of = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    positions = [
        ShadowPosition(
            target_date=date(2026, 11, 10),
            station_id="NYC",
            statistic="highest",
            event_id="event-a",
            notional=20.0,
        ),
        ShadowPosition(
            target_date=date(2026, 11, 11),
            station_id="NYC",
            statistic="highest",
            event_id=None,
            notional=30.0,
        ),
    ]
    pnls = [
        ShadowPnl(settled_at=datetime(2026, 11, 8, 12, 0, tzinfo=UTC), pnl=100.0),
        ShadowPnl(settled_at=datetime(2026, 11, 9, 12, 0, tzinfo=UTC), pnl=-50.0),
        ShadowPnl(settled_at=datetime(2026, 11, 10, 9, 0, tzinfo=UTC), pnl=-20.0),
        ShadowPnl(settled_at=datetime(2026, 11, 11, 12, 0, tzinfo=UTC), pnl=999.0),
    ]

    paper = build_paper_portfolio(positions, pnls, bankroll=1000.0, as_of=as_of)

    assert paper.open_positions == 2
    assert paper.realized_pnl == pytest.approx(30.0)
    assert paper.realized_pnl_today == pytest.approx(-20.0)
    assert paper.current_equity == pytest.approx(1030.0)
    assert paper.peak_equity == pytest.approx(1100.0)
    assert paper.drawdown_fraction == pytest.approx(70.0 / 1100.0)
    assert paper.state.total_notional == pytest.approx(50.0)
    assert paper.state.event_notional == {
        "event-a": pytest.approx(20.0),
        "NYC|highest|2026-11-11": pytest.approx(30.0),
    }
    assert paper.state.station_notional == {
        "NYC|2026-11-10": pytest.approx(20.0),
        "NYC|2026-11-11": pytest.approx(30.0),
    }
    assert paper.state.open_events == {"event-a", "NYC|highest|2026-11-11"}


def test_paper_portfolio_without_positions_has_no_drawdown() -> None:
    paper = build_paper_portfolio(
        [],
        [],
        bankroll=500.0,
        as_of=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    )
    assert paper.open_positions == 0
    assert paper.realized_pnl == 0.0
    assert paper.drawdown_fraction == 0.0
    assert paper.state.total_notional == 0.0


def test_paper_portfolio_ignores_future_settlements() -> None:
    as_of = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    paper = build_paper_portfolio(
        [],
        [ShadowPnl(settled_at=datetime(2026, 11, 10, 12, 0, 1, tzinfo=UTC), pnl=50.0)],
        bankroll=1000.0,
        as_of=as_of,
    )
    assert paper.realized_pnl == 0.0
    assert paper.drawdown_fraction == 0.0


def test_paper_portfolio_rejects_invalid_inputs() -> None:
    as_of = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="bankroll"):
        build_paper_portfolio([], [], bankroll=0.0, as_of=as_of)
    with pytest.raises(ValueError, match="timezone-aware"):
        build_paper_portfolio([], [], bankroll=1000.0, as_of=datetime(2026, 11, 10))
    with pytest.raises(ValueError, match="notional"):
        build_paper_portfolio(
            [
                ShadowPosition(
                    target_date=date(2026, 11, 10),
                    station_id="NYC",
                    statistic="highest",
                    event_id=None,
                    notional=-1.0,
                )
            ],
            [],
            bankroll=1000.0,
            as_of=as_of,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        build_paper_portfolio(
            [],
            [ShadowPnl(settled_at=datetime(2026, 11, 10), pnl=1.0)],
            bankroll=1000.0,
            as_of=as_of,
        )
