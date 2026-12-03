from __future__ import annotations

import json
import os
import sys
from dataclasses import fields
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from polyweather.domain.predictions import ModelVersion
from polyweather.models.artifacts import NOWCAST_FLOOR_MODEL_FAMILY
from polyweather.models.challenger import VersionScore, recommend_champion
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore
from scripts import challenger_report
from scripts.challenger_report import _scores_from_rows
from scripts.challenger_weekly import _scopes

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _score(version: str, *, ladders: int, brier: float, logloss: float = 1.0) -> VersionScore:
    return VersionScore(
        model_version=version,
        model_family="test",
        n_ladders=ladders,
        n_brackets=ladders * 10,
        brier=brier,
        logloss=logloss,
        top1=0.5,
    )


def test_challenger_requires_minimum_ladders_and_brier_gain() -> None:
    result = recommend_champion(
        [
            _score("old", ladders=100, brier=0.50),
            _score("new", ladders=29, brier=0.10),
        ],
        current_champion="old",
        min_ladders=30,
        min_improvement=0.005,
    )
    assert result.promote is False
    assert result.best_version == "old"
    assert result.reason == "champion_is_best"

    result = recommend_champion(
        [
            _score("old", ladders=100, brier=0.50),
            _score("new", ladders=100, brier=0.497),
        ],
        current_champion="old",
        min_ladders=30,
        min_improvement=0.005,
    )
    assert result.promote is False
    assert result.reason == "insufficient_improvement"


def test_challenger_promotes_on_clear_gain_and_handles_missing_champion() -> None:
    result = recommend_champion(
        [
            _score("old", ladders=100, brier=0.50),
            _score("new", ladders=100, brier=0.45),
        ],
        current_champion="old",
        min_ladders=30,
        min_improvement=0.005,
    )
    assert result.promote is True
    assert result.best_version == "new"
    assert result.reason == "challenger_brier_gain"

    result = recommend_champion(
        [_score("new", ladders=100, brier=0.45)],
        min_ladders=30,
    )
    assert result.promote is True
    assert result.reason == "no_champion"


def test_underpowered_champion_is_replaced_only_by_eligible_version() -> None:
    result = recommend_champion(
        [
            _score("old", ladders=5, brier=0.40),
            _score("new", ladders=40, brier=0.60),
        ],
        current_champion="old",
        min_ladders=30,
    )
    assert result.promote is True
    assert result.best_version == "new"
    assert result.reason == "champion_underpowered"


def test_scores_from_rows_keeps_only_complete_ladders() -> None:
    base = [
        1,
        "ensemble-v1",
        1,
        date(2026, 11, 10),
        "KLAX",
        "highest",
        "event-1",
        "70",
        "closed",
        69.5,
        70.5,
        "F",
        0.8,
        None,
        None,
        None,
        70.2,
        "F",
        date(2026, 11, 9),
    ]
    second = list(base)
    second[7] = "71"
    second[8] = "closed"
    second[9] = 70.5
    second[10] = 71.5
    second[12] = 0.2
    incomplete = list(second)
    incomplete[0] = 2
    incomplete[16] = 80.2

    scores = _scores_from_rows(
        [tuple(base), tuple(second), tuple(incomplete)],
        {"ensemble-v1": "equal_weight_residual_ensemble"},
    )

    assert len(scores) == 1
    assert scores[0].model_version == "ensemble-v1"
    assert scores[0].n_ladders == 1
    assert scores[0].n_brackets == 2
    assert scores[0].brier == pytest.approx(0.04)

    # A unit mismatch in one bracket invalidates the whole ladder; it must not
    # leave a single surviving row that looks like a complete settled group.
    mismatch = list(second)
    mismatch[11] = "C"
    assert (
        _scores_from_rows(
            [tuple(base), tuple(mismatch)],
            {"ensemble-v1": "equal_weight_residual_ensemble"},
        )
        == []
    )

    missing_label = list(second)
    missing_label[16] = None
    assert (
        _scores_from_rows(
            [tuple(base), tuple(missing_label)],
            {"ensemble-v1": "equal_weight_residual_ensemble"},
        )
        == []
    )

    late_artifact = list(base)
    late_artifact[18] = date(2026, 11, 10)
    assert (
        _scores_from_rows(
            [tuple(late_artifact)],
            {"ensemble-v1": "equal_weight_residual_ensemble"},
        )
        == []
    )


def test_gate_recommendation_requires_settled_positive_pnl() -> None:
    from dataclasses import replace

    from polyweather.models.challenger import gate_recommendation

    base = _score("new", ladders=100, brier=0.45)
    recommendation = recommend_champion([base], min_ladders=30)
    assert recommendation.promote is True

    gated = gate_recommendation(
        recommendation,
        [replace(base, n_settled=0, net_pnl=0.0)],
        min_settled=30,
        min_net_pnl=0.0,
    )
    assert gated.promote is False
    assert gated.reason == "insufficient_settled_economics"

    gated = gate_recommendation(
        recommendation,
        [replace(base, n_settled=40, net_pnl=-0.01)],
        min_settled=30,
        min_net_pnl=0.0,
    )
    assert gated.promote is False
    assert gated.reason == "non_positive_net_pnl"

    gated = gate_recommendation(
        recommendation,
        [replace(base, n_settled=40, net_pnl=1.0)],
        min_settled=30,
        min_net_pnl=0.0,
    )
    assert gated.promote is True
    assert gated.reason == "no_champion"


_OBSERVED_AT = datetime(2026, 11, 10, 12, tzinfo=UTC)
_AS_OF = datetime(2026, 11, 10, 12, tzinfo=UTC)
_TARGET = date(2026, 11, 10)
# KLAX reaches the 10-ladder station threshold, KHOU stops one short.
_KLAX_P = (0.50, 0.55, 0.60, 0.65, 0.70, 0.45, 0.40, 0.35, 0.30, 0.25)
_KHOU_P = (0.50,) * 9


def _report_rows(
    *,
    run_id: int,
    station: str,
    probabilities: tuple[float, ...],
    market: bool,
    start_prediction: int,
) -> list[tuple[object, ...]]:
    rows: list[tuple[object, ...]] = []
    prediction_id = start_prediction
    for index, probability in enumerate(probabilities):
        event = f"{station}-event-{index}"
        for label, low, high, value in (
            ("69-70F", 69.5, 70.5, probability),
            ("70-71F", 70.5, 71.5, 1.0 - probability),
        ):
            rows.append(
                (
                    run_id,
                    "nowcast-v1",
                    1,
                    _TARGET,
                    station,
                    "highest",
                    event,
                    label,
                    "closed",
                    low,
                    high,
                    "F",
                    value,
                    0.50 if market else None,
                    "book" if market else None,
                    _OBSERVED_AT if market else None,
                    70.2,
                    "F",
                    date(2026, 11, 9),
                    _AS_OF,
                    prediction_id,
                    f"{event}-market",
                    f"{event}-{label}-token",
                    0.4,
                ),
            )
            prediction_id += 1
    return rows


_CHALLENGER_ROWS = _report_rows(
    run_id=1,
    station="KLAX",
    probabilities=_KLAX_P,
    market=True,
    start_prediction=100,
) + _report_rows(
    run_id=2,
    station="KHOU",
    probabilities=_KHOU_P,
    market=False,
    start_prediction=200,
)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _Conn:
    def execute(self, sql: str, _params: object) -> _Result:
        if "FROM model_versions" in sql:
            return _Result([("nowcast-v1", "nowcast_floor", "champion", 1)])
        return _Result(_CHALLENGER_ROWS)


class _Store:
    def __init__(self, _dsn: str) -> None:
        self.conn = _Conn()

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def latest_book(self, _token_id: str, *, as_of: datetime) -> None:
        return None


def _run_report(monkeypatch, capsys, *extra: str) -> str:
    monkeypatch.setattr(challenger_report, "PostgresStore", _Store)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "challenger_report.py",
            "--start",
            "2026-11-09",
            "--end",
            "2026-11-10",
            *extra,
        ],
    )
    assert challenger_report.main() == 0
    return capsys.readouterr().out


def test_report_keeps_version_line_and_adds_per_station_rows(
    monkeypatch,
    capsys,
) -> None:
    text = _run_report(monkeypatch, capsys)

    assert text == (
        "window=2026-11-09..2026-11-10 min_ladders=30 min_improvement=0.0050 "
        "min_settled=30 min_net_pnl=0.0000 family=None lead=None\n"
        "version=nowcast-v1 family=nowcast_floor ladders=19 brackets=38 "
        "brier=0.2743 logloss=0.7464 top1=0.737 settled=0 pnl=0.0000 roi=0.00% "
        "fill=0.00%\n"
        "  station=KHOU ladders=9 sufficient=false brier=0.2500 logloss=0.6931 "
        "slope=- market_n=0 skill=-\n"
        "  station=KLAX ladders=10 sufficient=true brier=0.2963 logloss=0.7944 "
        "slope=-0.5876 market_n=20 skill=-0.1850\n"
        "current=nowcast-v1 best=None promote=False reason=no_eligible_version "
        "persisted=0\n"
    )


def test_report_json_keeps_existing_keys_and_adds_stations(
    monkeypatch,
    capsys,
) -> None:
    payload = json.loads(_run_report(monkeypatch, capsys, "--json"))

    assert len(payload["scores"]) == 1
    score = payload["scores"][0]
    assert score["model_version"] == "nowcast-v1"
    assert score["n_ladders"] == 19
    assert set(score) == {field.name for field in fields(VersionScore)} | {"stations"}
    assert [
        {key: value for key, value in station.items() if key != "metrics"}
        for station in score["stations"]
    ] == [
        {"station": "KHOU", "n_ladders": 9, "sufficient": False},
        {"station": "KLAX", "n_ladders": 10, "sufficient": True},
    ]
    assert score["stations"][1]["metrics"]["brier"] == 0.29625
    assert score["stations"][1]["metrics"]["calibration_slope"] == pytest.approx(
        -0.5875907248226211,
    )
    assert score["stations"][0]["metrics"]["calibration_slope"] is None
    assert payload["recommendation"]["reason"] == "no_eligible_version"


def test_counterfactual_replay_selects_best_edge_and_settles() -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    from polyweather.data.clob import BookLevel, OrderBook
    from polyweather.domain.models import Bracket, BracketKind, Unit
    from polyweather.execution import OrderPolicy
    from polyweather.models.counterfactual import ReplayPrediction, replay_counterfactual

    as_of = datetime(2026, 11, 10, 15, tzinfo=UTC)
    bracket = Bracket(
        label="70-71F",
        kind=BracketKind.CLOSED,
        low=Decimal("69.5"),
        high=Decimal("70.5"),
        unit=Unit.F,
    )
    row = ReplayPrediction(
        run_id=1,
        model_version="v1",
        target_date=as_of.date(),
        run_as_of=as_of,
        prediction_id=1,
        station_id="KNYC",
        statistic="highest",
        event_id="event-1",
        market_id="market-1",
        token_id="token-1",
        bracket=bracket,
        probability_lcb=0.80,
        label_value=Decimal("70.2"),
        label_unit=Unit.F,
    )
    book = OrderBook(
        token_id="token-1",
        market="market-1",
        bids=(),
        asks=(BookLevel(price=Decimal("0.70"), size=Decimal("100")),),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("5"),
        neg_risk=False,
        timestamp=None,
    )
    result = replay_counterfactual(
        [row],
        load_book=lambda token, at: (as_of, book),
        policy=OrderPolicy(
            max_shares=10.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
        ),
    )["v1"]
    assert result["n_decisions"] == 1
    assert result["n_orders"] == 1
    assert result["n_filled"] == 1
    assert result["n_settled"] == 1
    assert result["net_pnl"] == pytest.approx(2.895)
    assert result["roi"] == pytest.approx(2.895 / 7.105)

    # A stale book never becomes evidence.
    stale = replay_counterfactual(
        [row],
        load_book=lambda token, at: (as_of.replace(year=2026, month=11, day=9), book),
        policy=OrderPolicy(
            max_shares=10.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
        ),
        max_book_age_seconds=300.0,
    )
    assert stale == {}


def test_counterfactual_converts_celsius_label_to_fahrenheit_bracket() -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    from polyweather.data.clob import BookLevel, OrderBook
    from polyweather.domain.models import Bracket, BracketKind, Unit
    from polyweather.execution import OrderPolicy
    from polyweather.models.counterfactual import ReplayPrediction, replay_counterfactual

    as_of = datetime(2026, 11, 10, 15, tzinfo=UTC)
    bracket = Bracket(
        label="70-71F",
        kind=BracketKind.CLOSED,
        low=Decimal("69.5"),
        high=Decimal("70.5"),
        unit=Unit.F,
    )
    row = ReplayPrediction(
        run_id=1,
        model_version="v1",
        target_date=as_of.date(),
        run_as_of=as_of,
        prediction_id=1,
        station_id="EGLC",
        statistic="highest",
        event_id="event-1",
        market_id="market-1",
        token_id="token-1",
        bracket=bracket,
        probability_lcb=0.80,
        label_value=Decimal("21.2"),  # 70.16 F, inside the bracket
        label_unit=Unit.C,
    )
    book = OrderBook(
        token_id="token-1",
        market="market-1",
        bids=(),
        asks=(BookLevel(price=Decimal("0.70"), size=Decimal("100")),),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("5"),
        neg_risk=False,
        timestamp=None,
    )
    result = replay_counterfactual(
        [row],
        load_book=lambda token, at: (as_of, book),
        policy=OrderPolicy(
            max_shares=10.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
        ),
    )["v1"]
    assert result["n_settled"] == 1
    assert result["wins"] == 1
    assert result["net_pnl"] == pytest.approx(2.895)


def test_counterfactual_selects_one_best_edge_trade_per_event() -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    from polyweather.data.clob import BookLevel, OrderBook
    from polyweather.domain.models import Bracket, BracketKind, Unit
    from polyweather.execution import OrderPolicy
    from polyweather.models.counterfactual import ReplayPrediction, replay_counterfactual

    as_of = datetime(2026, 11, 10, 15, tzinfo=UTC)

    def row(label: str, low: str, high: str, token: str, lcb: float) -> ReplayPrediction:
        return ReplayPrediction(
            run_id=1,
            model_version="v1",
            target_date=as_of.date(),
            run_as_of=as_of,
            prediction_id=1 if token == "low" else 2,
            station_id="KNYC",
            statistic="highest",
            event_id="event-1",
            market_id="market-1",
            token_id=token,
            bracket=Bracket(
                label=label,
                kind=BracketKind.CLOSED,
                low=Decimal(low),
                high=Decimal(high),
                unit=Unit.F,
            ),
            probability_lcb=lcb,
            label_value=Decimal("70.2"),
            label_unit=Unit.F,
        )

    def book(token: str, ask: str) -> OrderBook:
        return OrderBook(
            token_id=token,
            market="market-1",
            bids=(),
            asks=(BookLevel(price=Decimal(ask), size=Decimal("100")),),
            tick_size=Decimal("0.01"),
            min_order_size=Decimal("5"),
            neg_risk=False,
            timestamp=None,
        )

    books = {
        "low": (as_of, book("low", "0.50")),
        "high": (as_of, book("high", "0.70")),
    }
    result = replay_counterfactual(
        [
            # The false lower bracket has the larger executable edge, so the
            # replay must select it and record one loss, not both brackets.
            row("70-71F", "69.5", "70.5", "high", 0.80),
            row("69-70F", "68.5", "69.5", "low", 0.80),
        ],
        load_book=lambda token, at: books[token],
        policy=OrderPolicy(
            max_shares=100.0,
            min_order_size=5.0,
            min_edge=0.05,
            fee_rate=0.05,
        ),
    )["v1"]
    assert result["n_decisions"] == 2
    assert result["n_orders"] == 2
    assert result["n_filled"] == 1
    assert result["n_settled"] == 1
    assert result["fill_rate"] == 0.5
    assert result["wins"] == 0
    assert result["net_pnl"] < 0


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_scopes_discovers_the_epsilon_floored_challenger() -> None:
    """A registered challenger version is scored without a scope list change."""
    assert TEST_DSN is not None
    config = {"lead_days": 1, "ladder_floor": 1e-3}
    version = ModelVersion(
        model_version=f"test-floor-{uuid4().hex}-floor1e-3",
        model_family=NOWCAST_FLOOR_MODEL_FAMILY,
        data_cutoff=date(2026, 11, 12),
        config_hash=payload_hash(config),
        config=config,
        artifact_path="/tmp/challenger.json",
        artifact_sha256="a" * 64,
    )
    with PostgresStore(TEST_DSN) as store:
        try:
            store.record_model_version(version)
            store.commit()
            assert (NOWCAST_FLOOR_MODEL_FAMILY, 1) in _scopes(TEST_DSN)
        finally:
            store.conn.execute(
                "DELETE FROM model_versions WHERE model_version = %s",
                (version.model_version,),
            )
            store.commit()
