"""Per-station breakdown of the forward evaluation report."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime

from scripts import evaluate_predictions

OBSERVED_AT = datetime(2026, 11, 10, 12, tzinfo=UTC)
TARGET = date(2026, 11, 10)

# KLAX reaches the 10-ladder threshold, KHOU stops one ladder short of it.
KLAX_P = (0.50, 0.55, 0.60, 0.65, 0.70, 0.45, 0.40, 0.35, 0.30, 0.25)
KHOU_P = (0.50,) * 9


def _rows(
    *,
    run_id: int,
    station: str,
    probabilities: tuple[float, ...],
    market: bool,
) -> list[tuple[object, ...]]:
    rows: list[tuple[object, ...]] = []
    for index, probability in enumerate(probabilities):
        event = f"{station}-event-{index}"
        for label, low, high, value in (
            ("69-70F", 69.5, 70.5, probability),
            ("70-71F", 70.5, 71.5, 1.0 - probability),
        ):
            rows.append(
                (
                    run_id,
                    OBSERVED_AT,
                    TARGET,
                    "nowcast",
                    "nowcast-v1",
                    1,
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
                    OBSERVED_AT if market else None,
                    70.2,
                    "F",
                ),
            )
    return rows


ROWS = _rows(run_id=1, station="KLAX", probabilities=KLAX_P, market=True) + _rows(
    run_id=2,
    station="KHOU",
    probabilities=KHOU_P,
    market=False,
)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _Conn:
    def execute(self, _sql: str, _params: object) -> _Result:
        return _Result(ROWS)


class _Store:
    def __init__(self, _dsn: str) -> None:
        self.conn = _Conn()

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _report(monkeypatch, capsys, *extra: str) -> str:
    monkeypatch.setattr(evaluate_predictions, "PostgresStore", _Store)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evaluate_predictions.py",
            "--start",
            "2026-11-09",
            "--end",
            "2026-11-10",
            *extra,
        ],
    )
    assert evaluate_predictions.main() == 0
    return capsys.readouterr().out


def test_aggregate_keeps_existing_lines_and_adds_per_station_rows(
    monkeypatch,
    capsys,
) -> None:
    text = _report(monkeypatch, capsys, "--aggregate", "--reliability")

    assert text == (
        "run=1 target=2026-11-10 station=KLAX model=nowcast version=nowcast-v1 "
        "role=- lead=1 n=20 brier=0.2963 logloss=0.7944 ece=0.1750 slope=-0.5876 "
        "top1=0.500 market_n=20 model_brier_market=0.2963 market_brier=0.2500 "
        "market_logloss=0.6931 skill=-0.1850\n"
        "run=2 target=2026-11-10 station=KHOU model=nowcast version=nowcast-v1 "
        "role=- lead=1 n=18 brier=0.2500 logloss=0.6931 ece=0.0000 slope=0.0000 "
        "top1=1.000 market_n=0 model_brier_market=nan market_brier=nan "
        "market_logloss=nan skill=+nan\n"
        "aggregate version=nowcast-v1 role=- n=38 brier=0.2743 logloss=0.7464 "
        "ece=0.0921 slope=-0.5876 top1=0.737 market_n=20 "
        "model_brier_market=0.2963 market_brier=0.2500 market_logloss=0.6931 "
        "skill=-0.1850\n"
        "  lower upper n mean_p observed\n"
        "  0.20 0.30 1 0.2500 1.0000\n"
        "  0.30 0.40 4 0.3250 0.5000\n"
        "  0.40 0.50 4 0.4250 0.5000\n"
        "  0.50 0.60 22 0.5045 0.5000\n"
        "  0.60 0.70 4 0.6250 0.5000\n"
        "  0.70 0.80 3 0.7167 0.3333\n"
        "  station=KHOU ladders=9 sufficient=false brier=0.2500 logloss=0.6931 "
        "slope=- market_n=0 skill=-\n"
        "  station=KLAX ladders=10 sufficient=true brier=0.2963 logloss=0.7944 "
        "slope=-0.5876 market_n=20 skill=-0.1850\n"
        "skipped converted_units=0 incomplete_groups=0 snapshot_runs=0 "
        "cutoff_runs=0 unlocked_runs=0\n"
    )


def test_aggregate_json_keeps_existing_keys_and_adds_stations(
    monkeypatch,
    capsys,
) -> None:
    payload = json.loads(_report(monkeypatch, capsys, "--aggregate", "--json"))

    assert payload["status"] == "ok"
    assert [entry["model_version"] for entry in payload["aggregate"]] == ["nowcast-v1"]
    entry = payload["aggregate"][0]
    assert set(entry) == {"model_version", "role", "metrics", "reliability", "stations"}
    assert entry["metrics"]["n"] == 38.0
    assert entry["stations"] == [
        {
            "station": "KHOU",
            "n_ladders": 9,
            "sufficient": False,
            "metrics": {
                "n": 18.0,
                "brier": 0.25,
                "logloss": 0.6931471805599453,
                "ece": 0.0,
                "calibration_slope": None,
                "top1": 1.0,
                "n_market": 0.0,
                "model_brier_market": None,
                "market_brier": None,
                "market_logloss": None,
                "skill": None,
            },
        },
        {
            "station": "KLAX",
            "n_ladders": 10,
            "sufficient": True,
            "metrics": {
                "n": 20.0,
                "brier": 0.29625,
                "logloss": 0.7944155383149174,
                "ece": 0.175,
                "calibration_slope": -0.5875907248226211,
                "top1": 0.5,
                "n_market": 20.0,
                "model_brier_market": 0.29625,
                "market_brier": 0.25,
                "market_logloss": 0.6931471805599453,
                "skill": -0.18500000000000005,
            },
        },
    ]


def test_stations_are_only_added_with_aggregate(monkeypatch, capsys) -> None:
    text = _report(monkeypatch, capsys)

    assert "station=KLAX ladders=" not in text
    assert "aggregate version=" not in text
