from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from polyweather.domain.brackets import parse_bracket_label
from polyweather.engine.config import load_config
from polyweather.engine.decide import Book, Level
from polyweather.engine.model import (
    BlendedEstimate,
    BracketProbability,
    RiseEstimate,
)
from polyweather.engine.runner import Engine, _sell_proceeds


def test_sell_proceeds_use_the_exact_fill() -> None:
    sold, proceeds = _sell_proceeds(10.0, 0.50, 0.05, 10.0)
    assert sold == 10.0
    assert proceeds == pytest.approx(4.95)


def test_sell_proceeds_clamp_overfill_and_allocate_fee() -> None:
    # The exchange reported 12 shares but the local position held only 10:
    # book proceeds and fee for 10, not 12.
    sold, proceeds = _sell_proceeds(12.0, 0.50, 0.12, 10.0)
    assert sold == 10.0
    assert proceeds == pytest.approx(10.0 * 0.50 - 0.10)


@pytest.mark.parametrize("with_forecast", [True, False])
def test_recorded_predictions_keep_what_the_entry_gate_saw(with_forecast: bool) -> None:
    analog = RiseEstimate(n=100, counts={0: 80, 2: 20}, conditioned_on_gap=True)
    forecast = RiseEstimate(n=50, counts={2: 50}, conditioned_on_gap=False)
    item = SimpleNamespace(
        market_id="m", yes_token="y", no_token="n", bracket=parse_bracket_label("72-73°F")
    )
    view: Any = SimpleNamespace(
        priced=True,
        next_report_at=datetime(2026, 12, 14, 21, tzinfo=UTC),
        high_turned=True,
        open_tail=0.0,
        max_so_far=70,
        estimate=BlendedEstimate(analog, forecast, 0.25) if with_forecast else analog,
        probabilities={"m": BracketProbability(p=0.4, p_lcb=0.3, p_ucb=0.5)},
        ladder=SimpleNamespace(event_id="e", target_date=date(2026, 12, 14), brackets=[item]),
    )
    recorded: list[dict[str, Any]] = []
    engine = Engine.__new__(Engine)
    engine.config = load_config({})
    engine.store = SimpleNamespace(record_predictions=recorded.extend)  # type: ignore[assignment]
    books = {
        "y": Book(
            token_id="y",
            bids=(Level(0.40, 10),),
            asks=(Level(0.44, 10),),
            tick_size=0.01,
            min_order_size=5,
        )
    }
    engine._record_predictions([view], books, datetime(2026, 12, 14, 20, 40, tzinfo=UTC))
    [row] = recorded
    assert (row["p"], row["p_lcb"], row["p_ucb"]) == (0.4, 0.3, 0.5)
    assert row["analog_p"] == pytest.approx(0.2)
    assert row["forecast_p"] == (1.0 if with_forecast else None)
