#!/usr/bin/env python
"""Score archived closed markets and the deterministic baseline on one ladder.

For each closed event in the date range this script takes the market YES prices
at a local cutoff, normalizes them into a probability ladder, and compares that
ladder with the empirical residual model fitted only on labels strictly before
the target date. It is a benchmark, not an execution simulation: by default
there are no fees, spreads, or fills.

With ``--nowcast-cutoff`` it also builds a METAR nowcast anchor at that local
hour, fits the nowcast residual model strictly before each target date, and
compares it with the market at the same cutoff. Ladders whose raw YES prices sum
above 1.20, or whose oldest last trade is older than ``--max-price-age-min``,
are treated as stale/illiquid and skipped; this mostly affects the thin
lowest-temperature markets.

With ``--calibration-artifact-out`` it fits and registers an isotonic/beta
calibrator on the nowcast probabilities from those closed market ladders,
recording ``bracket_source=market_catalog``. It requires ``--nowcast-cutoff``
and refuses ``--end`` at or after the forward holdout start.

With ``--distribution student_t`` the deterministic baseline uses a
Student-t residual distribution with an EWMA bias/scale state instead of the
empirical residual histogram.

With ``--ladder-floor`` the empirical ladder uses ``max(count/N, floor)``
renormalized with no pseudo-count instead of the Laplace ``--smoothing`` term
(the flag implies ``--smoothing 0`` and is rejected with ``--smoothing > 0``).
The G2 block always reports the zero-support winner count, the winning-bracket
log loss split by support, and the 0.7-1.0 reliability bins against +-0.05.

With ``--economic`` it buys at most one YES bracket per event at the raw
last-trade price plus ``--spread-cents``, rounded up to a one-cent tick, and
charges the documented taker fee. Closed-event history is backfilled at
15-minute fidelity, so use ``--price-lag-sec 900`` to exclude the cutoff bar.
The result is a sensitivity analysis, not an executable backtest:
`/prices-history` has no historical bid/ask depth, so the fill assumption is
unverified.

With ``--report-json PATH`` it writes a versioned Gate G3 JSON report with the
model metrics, G2 calibration scores, economic summary, walk-forward summary,
stress scenarios, and the stale-quote filter. The report is a summary of this
benchmark; it does not add historical depth or venue fill simulation.

Example:
    .venv/bin/python scripts/benchmark_closed.py \
        --start 2026-11-02 --end 2026-11-08 --cutoff-hour 6 --nowcast-cutoff 15

    .venv/bin/python scripts/benchmark_closed.py \
        --start 2026-10-04 --end 2026-11-08 --cutoff-hour 6 \
        --nowcast-cutoff 15 --economic --max-price-age-min 30 \
        --spread-cents 5 --price-lag-sec 900
"""

from __future__ import annotations

import argparse
import json
import os
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from math import exp, isfinite, log
from pathlib import Path
from zoneinfo import ZoneInfo

from polyweather.domain.catalog import (
    CatalogMarket,
    EventCatalog,
    build_catalogs,
    select_preferred_catalogs,
)
from polyweather.domain.models import SettlementStatistic, Unit, Venue
from polyweather.domain.predictions import ModelVersion
from polyweather.domain.settlement import temperature_for_unit
from polyweather.domain.stations import StationSpec, all_stations
from polyweather.execution.fill_engine import Quote, run_entry_backtest
from polyweather.execution.replay import datetime_to_ns
from polyweather.features.nowcast import observed_so_far_f
from polyweather.models.artifacts import NOWCAST_MODEL_FAMILY
from polyweather.models.baseline import (
    ForecastSample,
    NoResidualsError,
    brier_score,
    expected_calibration_error,
    fit_residuals,
    log_loss,
)
from polyweather.models.calibrate import (
    BetaCalibrator,
    IsotonicCalibrator,
    LadderTemperatureCalibrator,
    calibrate_probabilities,
    calibration_slope,
    shrink_probabilities,
)
from polyweather.models.calibration_artifacts import (
    CALIBRATION_ARTIFACT_SCHEMA,
    CALIBRATION_MODEL_FAMILY,
    write_calibration_artifact,
)
from polyweather.models.economics import (
    Trade,
    WalkForwardSummary,
    cluster_bootstrap_pnl,
    daily_pnl,
    max_drawdown,
    select_trade,
    stress_walk_forward,
    summarize_trades,
    walk_forward_bankroll,
)
from polyweather.models.evaluation import FORWARD_TEST_START, ranked_probability_score
from polyweather.models.nowcast import nowcast_anchor
from polyweather.models.prediction_eval import ScoredBracket, reliability_bins
from polyweather.models.student_t import NoStudentTError, fit_student_t_residuals
from polyweather.storage import payload_hash
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST = ("los-angeles", "houston", "denver", "seattle", "miami")
MAX_MARKET_SUM = Decimal("1.20")


@dataclass(frozen=True, slots=True)
class EconomicRow:
    """A selected trade plus the quote age that admitted its event."""

    target_date: date
    station: str
    trade: Trade
    price_age_min: float


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date: {value}") from exc


def _cutoff_utc(target_date: date, hour: int, timezone: str) -> datetime:
    local = datetime.combine(target_date, time(hour=hour), tzinfo=ZoneInfo(timezone))
    return local.astimezone(UTC)


def _to_f(value: Decimal, unit: Unit) -> Decimal:
    return temperature_for_unit(value, Unit.F) if unit is Unit.C else value


def _resolved_outcome(catalog: EventCatalog) -> str | None:
    winners = [
        market.bracket.label
        for market in catalog.markets
        if market.market.closed
        and len(market.market.outcome_prices) >= 2
        and market.market.outcome_prices[0] >= Decimal("0.99")
    ]
    return winners[0] if len(winners) == 1 else None


def _market_ladder(
    store: PostgresStore,
    catalog: EventCatalog,
    cutoff: datetime,
) -> tuple[dict[str, float], Decimal, float, dict[str, float]] | None:
    raw: dict[str, Decimal] = {}
    max_age_minutes = 0.0
    for item in catalog.markets:
        token_id = item.yes_token
        if token_id is None:
            return None
        point = store.latest_price(token_id, as_of=cutoff)
        if point is None:
            return None
        raw[item.bracket.label] = point[1]
        age_minutes = (cutoff - point[0]).total_seconds() / 60.0
        max_age_minutes = max(max_age_minutes, age_minutes)
    total = sum(raw.values(), Decimal(0))
    if total <= 0 or total > MAX_MARKET_SUM:
        return None
    return (
        {label: float(price / total) for label, price in raw.items()},
        total,
        max_age_minutes,
        {label: float(price) for label, price in raw.items()},
    )


def _model_ladder(
    store: PostgresStore,
    catalog: EventCatalog,
    *,
    model: str,
    lead_days: int,
    min_samples: int,
    smoothing: float,
    ladder_floor: float | None = None,
    label_as_of: datetime | None = None,
    distribution: str = "empirical",
    student_t_df: float = 5.0,
    student_t_halflife_days: float = 180.0,
    student_t_min_samples: int | None = None,
) -> dict[str, float] | None:
    ref = catalog.ref
    forecast = store.deterministic_forecast_value(
        station_id=catalog.station.station_id,
        date_local=ref.date,
        statistic=SettlementStatistic(ref.kind),
        model=model,
        lead_days=lead_days,
    )
    if forecast is None:
        return None
    samples = store.training_samples(
        model=model,
        lead_days=lead_days,
        end=ref.date - timedelta(days=1),
        label_as_of=label_as_of,
    )
    try:
        if distribution == "student_t":
            fitted = fit_student_t_residuals(
                samples,
                min_samples=(
                    student_t_min_samples if student_t_min_samples is not None else min_samples
                ),
                df=student_t_df,
                halflife_days=student_t_halflife_days,
                as_of=ref.date,
            )
        else:
            fitted = fit_residuals(samples, min_samples=min_samples)
    except ValueError:
        return None
    forecast_f = _to_f(forecast[0], forecast[1])
    try:
        if distribution == "student_t":
            return fitted.bracket_probabilities(
                station_id=catalog.station.station_id,
                statistic=SettlementStatistic(ref.kind),
                model=model,
                lead_days=lead_days,
                month=ref.date.month,
                forecast_f=forecast_f,
                brackets=catalog.brackets,
            )
        return fitted.bracket_probabilities(
            station_id=catalog.station.station_id,
            statistic=SettlementStatistic(ref.kind),
            model=model,
            lead_days=lead_days,
            month=ref.date.month,
            forecast_f=forecast_f,
            brackets=catalog.brackets,
            smoothing=smoothing,
            ladder_floor=ladder_floor,
        )
    except (NoResidualsError, NoStudentTError):
        return None


def _build_nowcast_samples(
    store: PostgresStore,
    samples: list[ForecastSample],
    *,
    cutoff_hour: int,
    late_high_hour: int,
    stations: dict[str, StationSpec],
    anchors: dict[tuple[str, date, SettlementStatistic], Decimal] | None = None,
) -> dict[tuple[str, date, SettlementStatistic], ForecastSample]:
    result: dict[tuple[str, date, SettlementStatistic], ForecastSample] = {}
    for sample in samples:
        station = stations.get(sample.station_id)
        if station is None:
            continue
        key = (sample.station_id, sample.date_local, sample.statistic)
        anchor = None if anchors is None else anchors.get(key)
        if anchor is None:
            observed = observed_so_far_f(
                store,
                station,
                sample.date_local,
                sample.statistic,
                cutoff_hour,
            )
            if observed is None:
                continue
            anchor = nowcast_anchor(
                sample.statistic,
                observed_f=observed,
                forecast_f=sample.forecast_f,
                cutoff_hour=cutoff_hour,
                late_high_hour=late_high_hour,
            )
        result[key] = ForecastSample(
            station_id=sample.station_id,
            date_local=sample.date_local,
            statistic=sample.statistic,
            model=f"nowcast@{cutoff_hour}",
            lead_days=cutoff_hour,
            forecast_f=anchor,
            observed_f=sample.observed_f,
        )
    return result


def _nowcast_ladder(
    nowcast_samples: dict[tuple[str, date, SettlementStatistic], ForecastSample],
    catalog: EventCatalog,
    *,
    min_samples: int,
    smoothing: float,
    ladder_floor: float | None = None,
) -> tuple[dict[str, float], dict[str, float], dict[str, int]] | None:
    ref = catalog.ref
    sample = nowcast_samples.get(
        (catalog.station.station_id, ref.date, SettlementStatistic(ref.kind)),
    )
    if sample is None:
        return None
    training = [item for item in nowcast_samples.values() if item.date_local < ref.date]
    try:
        fitted = fit_residuals(training, min_samples=min_samples)
    except ValueError:
        return None
    try:
        probabilities = fitted.bracket_probabilities(
            station_id=sample.station_id,
            statistic=sample.statistic,
            model=sample.model,
            lead_days=sample.lead_days,
            month=ref.date.month,
            forecast_f=sample.forecast_f,
            brackets=catalog.brackets,
            smoothing=smoothing,
            ladder_floor=ladder_floor,
        )
        intervals = fitted.bracket_probabilities_with_lcb(
            station_id=sample.station_id,
            statistic=sample.statistic,
            model=sample.model,
            lead_days=sample.lead_days,
            month=ref.date.month,
            forecast_f=sample.forecast_f,
            brackets=catalog.brackets,
            ladder_floor=ladder_floor,
        )
        counts = fitted.bracket_counts(
            station_id=sample.station_id,
            statistic=sample.statistic,
            model=sample.model,
            lead_days=sample.lead_days,
            month=ref.date.month,
            forecast_f=sample.forecast_f,
            brackets=catalog.brackets,
        )
    except NoResidualsError:
        return None
    return probabilities, {label: interval[1] for label, interval in intervals.items()}, counts


def _replay_trade_nautilus(
    item: CatalogMarket,
    *,
    fill: float,
    quote_ts: datetime,
    quantity: Decimal,
    fee_rate: float,
    won: bool,
    description: str,
) -> tuple[float, float] | None:
    """Replay one selected bracket through the in-repo engine with a synthetic L1 ask."""
    token_id = item.yes_token
    market_id = item.market.market_id
    if token_id is None or market_id is None:
        return None
    ask = Decimal(str(fill))
    quote = Quote(
        ts_ns=datetime_to_ns(quote_ts),
        bid=max(Decimal("0.001"), ask - Decimal("0.01")),
        ask=ask,
        bid_size=quantity,
        ask_size=quantity,
    )
    result = run_entry_backtest(
        token_id=token_id,
        market_id=market_id,
        quotes=[quote],
        quantity=quantity,
        limit_price=ask,
        fee_rate=Decimal(str(fee_rate)),
        settlement_price=Decimal("1") if won else Decimal("0"),
        description=description,
    )
    if result.account_pnl is None:
        return None
    return float(result.account_pnl), won


def _walk_forward_report(
    summary: WalkForwardSummary,
    *,
    bankroll: float,
    daily_fraction: float,
    fill_fraction: float = 1.0,
) -> dict[str, object]:
    return {
        "start_bankroll": bankroll,
        "final_bankroll": summary.final_bankroll,
        "total_pnl": summary.total_pnl,
        "roi": summary.total_pnl / bankroll if bankroll else 0.0,
        "days": summary.days,
        "trades": summary.trades,
        "wins": summary.wins,
        "hit_rate": summary.wins / summary.trades if summary.trades else 0.0,
        "skipped": summary.skipped,
        "max_drawdown": summary.max_drawdown,
        "max_drawdown_fraction": summary.max_drawdown_fraction,
        "sharpe": summary.sharpe,
        "halted": summary.halted,
        "halt_reason": summary.halt_reason,
        "daily_fraction": daily_fraction,
        "fill_fraction": fill_fraction,
    }


def _print_walk_forward_summary(
    prefix: str,
    label: str,
    summary: WalkForwardSummary,
    *,
    bankroll: float,
    daily_fraction: float,
    fill_fraction: float = 1.0,
) -> dict[str, object]:
    report = _walk_forward_report(
        summary,
        bankroll=bankroll,
        daily_fraction=daily_fraction,
        fill_fraction=fill_fraction,
    )
    sharpe = "nan" if summary.sharpe is None else f"{summary.sharpe:.4f}"
    halt_reason = summary.halt_reason or "none"
    print(
        f"\n{prefix} {label} start={bankroll:.4f} "
        f"final={summary.final_bankroll:.4f} pnl={summary.total_pnl:.4f} "
        f"roi={summary.total_pnl / bankroll * 100:.2f}% days={summary.days} "
        f"trades={summary.trades} wins={summary.wins} "
        f"skipped={summary.skipped} "
        f"max_drawdown={summary.max_drawdown:.4f} "
        f"max_drawdown_fraction={summary.max_drawdown_fraction:.4f} "
        f"sharpe={sharpe} halted={summary.halted} halt_reason={halt_reason} "
        f"daily_fraction={daily_fraction:.3f} fill_fraction={fill_fraction:.3f}",
    )
    return report


def _print_walk_forward_economic(
    label: str,
    rows: list[EconomicRow],
    *,
    bankroll: float,
    daily_fraction: float,
    max_daily_loss_fraction: float | None,
    max_drawdown_fraction: float | None,
) -> dict[str, object]:
    summary = walk_forward_bankroll(
        ((row.target_date, row.trade) for row in rows),
        bankroll=bankroll,
        daily_fraction=daily_fraction,
        max_daily_loss_fraction=max_daily_loss_fraction,
        max_drawdown_fraction=max_drawdown_fraction,
    )
    return _print_walk_forward_summary(
        "WALK_FORWARD",
        label,
        summary,
        bankroll=bankroll,
        daily_fraction=daily_fraction,
    )


def _print_walk_forward_stress(
    label: str,
    rows: list[EconomicRow],
    *,
    bankroll: float,
    daily_fraction: float,
    max_daily_loss_fraction: float | None,
    max_drawdown_fraction: float | None,
) -> list[dict[str, object]]:
    runs = stress_walk_forward(
        ((row.target_date, row.trade) for row in rows),
        bankroll=bankroll,
        daily_fraction=daily_fraction,
        max_daily_loss_fraction=max_daily_loss_fraction,
        max_drawdown_fraction=max_drawdown_fraction,
    )
    reports = []
    for run in runs:
        report = _print_walk_forward_summary(
            "STRESS",
            f"{label}/{run.name}",
            run.summary,
            bankroll=bankroll,
            daily_fraction=run.daily_fraction,
            fill_fraction=run.fill_fraction,
        )
        reports.append({"name": run.name, **report})
    return reports


def _print_walk_forward_stale(
    label: str,
    rows: list[EconomicRow],
    *,
    max_price_age_min: float,
    bankroll: float,
    daily_fraction: float,
    max_daily_loss_fraction: float | None,
    max_drawdown_fraction: float | None,
) -> dict[str, object]:
    limit = max_price_age_min / 2.0
    fresh = [row for row in rows if row.price_age_min <= limit]
    summary = walk_forward_bankroll(
        ((row.target_date, row.trade) for row in fresh),
        bankroll=bankroll,
        daily_fraction=daily_fraction,
        max_daily_loss_fraction=max_daily_loss_fraction,
        max_drawdown_fraction=max_drawdown_fraction,
    )
    report = _print_walk_forward_summary(
        "STRESS",
        f"{label}/stale_quote",
        summary,
        bankroll=bankroll,
        daily_fraction=daily_fraction,
    )
    print(
        f"  stale_threshold_min={limit:.1f} gate_min={max_price_age_min:.1f} "
        f"dropped={len(rows) - len(fresh)}",
    )
    return {
        "stale_threshold_min": limit,
        "gate_min": max_price_age_min,
        "dropped": len(rows) - len(fresh),
        "walk_forward": report,
    }


def _economic_report(
    rows: list[EconomicRow],
    event_counts: Counter[str],
    *,
    events: int,
    min_edge: float,
    spread: float,
    fee_rate: float,
    by_station: bool,
    bootstrap_seed: int,
) -> dict[str, object]:
    summary = summarize_trades(row.trade for row in rows)
    trades = int(summary["trades"])
    wins = int(summary["wins"])
    win_rate = wins / trades if trades else 0.0
    daily = daily_pnl((row.target_date, row.trade) for row in rows)
    drawdown = max_drawdown(daily[day] for day in sorted(daily))
    pnl_low, pnl_high = cluster_bootstrap_pnl(
        ((row.target_date, row.trade) for row in rows),
        seed=bootstrap_seed,
    )
    report: dict[str, object] = {
        "events": events,
        "trades": trades,
        "wins": wins,
        "hit_rate": win_rate,
        "selection_rate": trades / events if events else 0.0,
        "cost": summary["cost"],
        "pnl": summary["pnl"],
        "roi": summary["roi"],
        "max_drawdown": drawdown,
        "pnl_ci95": [pnl_low, pnl_high],
        "bootstrap_seed": bootstrap_seed,
        "min_edge": min_edge,
        "spread": spread,
        "fee_rate": fee_rate,
    }
    if by_station:
        groups: dict[str, list[EconomicRow]] = {}
        for row in rows:
            groups.setdefault(row.station, []).append(row)
        station_reports = []
        for station in sorted(event_counts):
            group = groups.get(station, [])
            station_summary = summarize_trades(row.trade for row in group)
            station_trades = int(station_summary["trades"])
            station_wins = int(station_summary["wins"])
            station_reports.append(
                {
                    "station": station,
                    "events": event_counts[station],
                    "trades": station_trades,
                    "wins": station_wins,
                    "hit_rate": (station_wins / station_trades if station_trades else 0.0),
                    "selection_rate": (
                        station_trades / event_counts[station] if event_counts[station] else 0.0
                    ),
                    "cost": station_summary["cost"],
                    "pnl": station_summary["pnl"],
                    "roi": station_summary["roi"],
                },
            )
        report["by_station"] = station_reports
    return report


def _print_economic(
    label: str,
    rows: list[EconomicRow],
    event_counts: Counter[str],
    *,
    events: int,
    min_edge: float,
    spread: float,
    fee_rate: float,
    by_station: bool,
    bootstrap_seed: int,
) -> dict[str, object]:
    report = _economic_report(
        rows,
        event_counts,
        events=events,
        min_edge=min_edge,
        spread=spread,
        fee_rate=fee_rate,
        by_station=by_station,
        bootstrap_seed=bootstrap_seed,
    )
    print(
        f"\nECONOMIC {label} events={report['events']} "
        f"trades={report['trades']} wins={report['wins']} "
        f"win_rate={report['hit_rate']:.4f} cost={report['cost']:.4f} "
        f"pnl={report['pnl']:.4f} roi={report['roi'] * 100:.2f}% "
        f"max_drawdown={report['max_drawdown']:.4f} "
        f"pnl_ci95=[{report['pnl_ci95'][0]:+.4f},{report['pnl_ci95'][1]:+.4f}] "
        f"bootstrap_seed={bootstrap_seed} "
        f"min_edge={min_edge:.3f} spread={spread:.3f} fee_rate={fee_rate:.3f}",
    )
    for station in report.get("by_station", []):
        print(
            f"  {station['station']} trades={station['trades']}/{station['events']} "
            f"wins={station['wins']} win_rate={station['hit_rate']:.4f} "
            f"cost={station['cost']:.4f} pnl={station['pnl']:.4f} "
            f"roi={station['roi'] * 100:.2f}%",
        )
    return report


def _write_report(path: str, report: dict[str, object]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(
        report,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    )
    target.write_text(encoded + "\n", encoding="utf-8")


def _print_economic_sweep(
    label: str,
    signals: list[tuple[str, dict[str, float], dict[str, float], str]],
    *,
    spreads: tuple[float, ...],
    fee_rates: tuple[float, ...],
    min_edges: tuple[float, ...],
) -> None:
    """Sweep one economic selection per event, never one trade per bracket."""
    print(f"\nECONOMIC SWEEP {label} events={len(signals)}")
    print("spread_cents fee_rate min_edge trades wins win_rate cost pnl roi")
    for spread_cents in spreads:
        for fee_rate in fee_rates:
            for min_edge in min_edges:
                trades = [
                    trade
                    for _, model_probs, market_probs, outcome in signals
                    if (
                        trade := select_trade(
                            model_probs,
                            market_probs,
                            outcome,
                            min_edge=min_edge,
                            spread=spread_cents / 100.0,
                            fee_rate=fee_rate,
                        )
                    )
                    is not None
                ]
                summary = summarize_trades(trades)
                trades_count = int(summary["trades"])
                wins = int(summary["wins"])
                win_rate = wins / trades_count if trades_count else 0.0
                print(
                    f"{spread_cents:.1f} {fee_rate:.4f} {min_edge:.3f} "
                    f"{trades_count} {wins} {win_rate:.4f} "
                    f"{summary['cost']:.4f} {summary['pnl']:.4f} "
                    f"{summary['roi'] * 100:.2f}%",
                )


def _top_bin_report(
    pairs: list[tuple[float, bool]],
    *,
    floor: float = 0.7,
    tolerance: float = 0.05,
    bins: int = 10,
) -> dict[str, object] | None:
    """Report the top reliability bins against a fixed tolerance.

    ``gap`` is the observed frequency minus the mean probability, so a positive
    gap is an under-predicted bin. ``within_tolerance`` covers only the bins
    that hold pairs; ``complete`` says whether every required bin was populated,
    so an empty bin is never counted as a pass.
    """
    if not pairs:
        return None

    def covers_floor(index: int) -> bool:
        """A bin counts when its upper edge sits above the floor."""
        return (index + 1) / bins > floor + 1e-12

    reported: list[dict[str, object]] = []
    present: set[float] = set()
    for item in reliability_bins(
        [
            ScoredBracket(group="g2", label="", probability=probability, outcome=outcome)
            for probability, outcome in pairs
        ],
        bins=bins,
    ):
        if not covers_floor(round(item.lower * bins)):
            continue
        gap = item.observed_rate - item.mean_probability
        present.add(round(item.lower, 6))
        reported.append(
            {
                "lower": item.lower,
                "upper": item.upper,
                "n": item.count,
                "mean_probability": item.mean_probability,
                "observed_rate": item.observed_rate,
                "gap": gap,
                # Float noise must not turn an exactly +-tolerance gap into a fail.
                "within": abs(gap) <= tolerance + 1e-9,
            },
        )
    required = [index / bins for index in range(bins) if covers_floor(index)]
    missing = [bound for bound in required if round(bound, 6) not in present]
    gaps = [abs(float(item["gap"])) for item in reported]
    within_tolerance = bool(reported) and all(bool(item["within"]) for item in reported)
    return {
        "lower": floor,
        "upper": 1.0,
        "tolerance": tolerance,
        "bins_required": len(required),
        "bins_present": len(reported),
        "bins": reported,
        "missing_bins": missing,
        "complete": not missing,
        "max_abs_gap": max(gaps) if gaps else None,
        "within_tolerance": within_tolerance,
    }


def _proper_metrics_report(
    rps_scores: list[float],
    calibration_pairs: list[tuple[float, bool]],
    market_rps_scores: list[float],
    market_calibration_pairs: list[tuple[float, bool]],
) -> dict[str, object] | None:
    if not rps_scores:
        return None
    return {
        "rps": sum(rps_scores) / len(rps_scores),
        "market_rps": (
            sum(market_rps_scores) / len(market_rps_scores) if market_rps_scores else None
        ),
        "ece": expected_calibration_error(calibration_pairs),
        "market_ece": expected_calibration_error(market_calibration_pairs),
        "calibration_slope": calibration_slope(calibration_pairs),
        "calibration_pairs": len(calibration_pairs),
        "top_bins": _top_bin_report(calibration_pairs),
    }


def _print_proper_metrics(
    label: str,
    rps_scores: list[float],
    calibration_pairs: list[tuple[float, bool]],
    market_rps_scores: list[float],
    market_calibration_pairs: list[tuple[float, bool]],
) -> dict[str, object] | None:
    report = _proper_metrics_report(
        rps_scores,
        calibration_pairs,
        market_rps_scores,
        market_calibration_pairs,
    )
    if report is None:
        return None
    slope = report["calibration_slope"]
    slope_text = f"{slope:.4f}" if slope is not None else "nan"
    market_rps = report["market_rps"]
    market_rps_text = f"{market_rps:.4f}" if market_rps is not None else "nan"
    print(
        f"G2 {label} rps={report['rps']:.4f} "
        f"market_rps={market_rps_text} ece={report['ece']:.4f} "
        f"market_ece={report['market_ece']:.4f} "
        f"calibration_slope={slope_text} "
        f"calibration_pairs={report['calibration_pairs']}",
    )
    top_bins = report["top_bins"]
    if top_bins is not None:
        max_abs_gap = top_bins["max_abs_gap"]
        max_abs_gap_text = f"{max_abs_gap:.4f}" if max_abs_gap is not None else "nan"
        detail = " ".join(
            f"{item['lower']:.2f}-{item['upper']:.2f} n={item['n']} gap={item['gap']:+.4f}"
            for item in top_bins["bins"]
        )
        print(
            f"G2 {label} top_bins={top_bins['lower']:.1f}-{top_bins['upper']:.1f} "
            f"tolerance={top_bins['tolerance']:.2f} "
            f"bins={top_bins['bins_present']}/{top_bins['bins_required']} "
            f"complete={str(top_bins['complete']).lower()} "
            f"within={str(top_bins['within_tolerance']).lower()} "
            f"max_abs_gap={max_abs_gap_text} {detail}".rstrip(),
        )
    return report


def _support_report(
    zero_support_logloss: list[float],
    supported_logloss: list[float],
) -> dict[str, object]:
    """Split the winning-bracket log loss by empirical support."""
    zero = list(zero_support_logloss)
    supported = list(supported_logloss)
    return {
        "events": len(zero) + len(supported),
        "zero_support_winners": len(zero),
        "supported_winners": len(supported),
        "winning_logloss_total": sum(zero) + sum(supported),
        "zero_support_logloss": sum(zero),
        "supported_logloss": sum(supported),
        "zero_support_mean_logloss": sum(zero) / len(zero) if zero else None,
        "supported_mean_logloss": sum(supported) / len(supported) if supported else None,
    }


def _print_support(label: str, report: dict[str, object]) -> None:
    supported_mean = report["supported_mean_logloss"]
    zero_mean = report["zero_support_mean_logloss"]
    supported_text = f"{supported_mean:.4f}" if supported_mean is not None else "nan"
    zero_text = f"{zero_mean:.4f}" if zero_mean is not None else "nan"
    print(
        f"G2 {label} support events={report['events']} "
        f"zero_support_winners={report['zero_support_winners']} "
        f"supported_winners={report['supported_winners']} "
        f"zero_support_logloss={report['zero_support_logloss']:.4f} "
        f"supported_logloss={report['supported_logloss']:.4f} "
        f"supported_mean={supported_text} "
        f"zero_support_mean={zero_text}",
    )


def _group_metrics(
    rows: list[tuple[object, ...]],
    *,
    label: str,
    model_brier_index: int,
    market_brier_index: int,
    model_logloss_index: int,
    market_logloss_index: int,
    model_top1_index: int,
    market_top1_index: int,
) -> None:
    groups: dict[str, list[tuple[object, ...]]] = {}
    for row in rows:
        groups.setdefault(str(row[1]), []).append(row)
    for station, group in sorted(groups.items()):
        count = len(group)
        print(
            f"  {station} n={count} "
            f"{label}_brier={sum(float(row[model_brier_index]) for row in group) / count:.4f} "
            f"market_brier={sum(float(row[market_brier_index]) for row in group) / count:.4f} "
            f"{label}_logloss={sum(float(row[model_logloss_index]) for row in group) / count:.4f} "
            f"market_logloss={sum(float(row[market_logloss_index]) for row in group) / count:.4f} "
            f"{label}_top1={sum(bool(row[model_top1_index]) for row in group) / count:.4f} "
            f"market_top1={sum(bool(row[market_top1_index]) for row in group) / count:.4f}",
        )


def _scores(probabilities: dict[str, float], outcome: str) -> tuple[float, float, bool]:
    return (
        brier_score(probabilities, outcome),
        log_loss(probabilities, outcome),
        max(probabilities, key=probabilities.get) == outcome,
    )


def _logit(probability: float) -> float:
    clipped = min(max(probability, 1e-9), 1.0 - 1e-9)
    return log(clipped / (1.0 - clipped))


def _sigmoid(value: float) -> float:
    if value >= 0.0:
        return 1.0 / (1.0 + exp(-value))
    exponent = exp(value)
    return exponent / (1.0 + exponent)


def _logit_blend(
    model_probabilities: dict[str, float],
    market_probabilities: dict[str, float],
    *,
    market_weight: float,
) -> dict[str, float] | None:
    """Blend two complete ladders in logit space and renormalize."""
    if not 0.0 <= market_weight <= 1.0:
        raise ValueError("market_weight must be in [0, 1]")
    if set(model_probabilities) != set(market_probabilities):
        return None
    if not model_probabilities:
        return None
    blended = {
        label: _sigmoid(
            (1.0 - market_weight) * _logit(probability)
            + market_weight * _logit(market_probabilities[label])
        )
        for label, probability in model_probabilities.items()
    }
    total = sum(blended.values())
    if total <= 0.0:
        return None
    return {label: probability / total for label, probability in blended.items()}


BlendRow = tuple[dict[str, float], str, tuple[str, ...]]
BlendSignal = tuple[date, str, dict[str, float], dict[str, float], str, tuple[str, ...]]


def _blend_rows(signals: list[BlendSignal], weight: float) -> list[BlendRow]:
    rows: list[BlendRow] = []
    for _, _, model, market, outcome, labels in signals:
        blended = _logit_blend(model, market, market_weight=weight)
        if blended is not None:
            rows.append((blended, outcome, labels))
    return rows


def _blend_scores(rows: list[BlendRow]) -> dict[str, float]:
    count = len(rows)
    return {
        "brier": sum(brier_score(probabilities, outcome) for probabilities, outcome, _ in rows)
        / count,
        "logloss": sum(log_loss(probabilities, outcome) for probabilities, outcome, _ in rows)
        / count,
        "rps": sum(
            ranked_probability_score(probabilities, outcome, labels)
            for probabilities, outcome, labels in rows
        )
        / count,
        "ece": expected_calibration_error(
            (probability, bracket == outcome)
            for probabilities, outcome, _ in rows
            for bracket, probability in probabilities.items()
        ),
        "top1": sum(
            max(probabilities, key=probabilities.get) == outcome
            for probabilities, outcome, _ in rows
        )
        / count,
    }


def _print_blend_metrics(
    label: str,
    signals: list[BlendSignal],
    weights: tuple[float, ...],
) -> None:
    print(f"\nBLEND {label} market=normalized_last_trade l2=unavailable")
    print("weight n brier logloss rps ece top1")
    for weight in weights:
        rows = _blend_rows(signals, weight)
        if not rows:
            print(f"{weight:.2f} 0 nan nan nan nan nan")
            continue
        scores = _blend_scores(rows)
        print(
            f"{weight:.2f} {len(rows)} {scores['brier']:.4f} "
            f"{scores['logloss']:.4f} {scores['rps']:.4f} "
            f"{scores['ece']:.4f} {scores['top1']:.4f}",
        )


WalkForwardRow = tuple[date, str, float, BlendRow, BlendRow, BlendRow]


def _walk_forward_rows(
    signals: list[BlendSignal],
    weights: tuple[float, ...],
    *,
    min_history: int,
    objective: str,
) -> list[WalkForwardRow]:
    """Return target rows with a weight chosen only from strictly earlier dates."""
    selected: list[WalkForwardRow] = []
    for target_date, station, model, market, outcome, labels in sorted(
        signals,
        key=lambda signal: signal[0],
    ):
        prior = [signal for signal in signals if signal[0] < target_date]
        if len(prior) < min_history:
            continue
        candidate_rows = {
            weight: rows for weight in weights if (rows := _blend_rows(prior, weight))
        }
        if not candidate_rows:
            continue
        weight = min(
            candidate_rows,
            key=lambda candidate: _blend_scores(candidate_rows[candidate])[objective],
        )
        blended = _logit_blend(model, market, market_weight=weight)
        if blended is not None:
            selected.append(
                (
                    target_date,
                    station,
                    weight,
                    (blended, outcome, labels),
                    (model, outcome, labels),
                    (market, outcome, labels),
                ),
            )
    return selected


def _market_entropy(probabilities: dict[str, float]) -> float:
    return -sum(
        probability * log(probability)
        for probability in probabilities.values()
        if probability > 0.0
    )


def _tercile_thresholds(values: list[float]) -> tuple[float, float]:
    ordered = sorted(values)
    return ordered[len(ordered) // 3], ordered[(2 * len(ordered)) // 3]


def _row_metric(row: BlendRow, metric: str) -> float:
    probabilities, outcome, labels = row
    if metric == "brier":
        return brier_score(probabilities, outcome)
    if metric == "logloss":
        return log_loss(probabilities, outcome)
    if metric == "rps":
        return ranked_probability_score(probabilities, outcome, labels)
    raise ValueError(f"unknown metric: {metric}")


def _cluster_bootstrap_pair_delta(
    rows: list[tuple[date, BlendRow, BlendRow]],
    *,
    metric: str,
    resamples: int = 2000,
    seed: int = 20261111,
) -> tuple[float, float]:
    """Bootstrap a metric delta by target date, not by bracket.

    Stations on the same date share weather and market conditions, so treating
    every bracket as independent would understate the interval. Dates are
    resampled with replacement and all rows for a sampled date are kept.
    """
    by_date: dict[date, list[tuple[date, BlendRow, BlendRow]]] = defaultdict(list)
    for row in rows:
        by_date[row[0]].append(row)
    dates = sorted(by_date)
    if not dates:
        return (0.0, 0.0)
    rng = random.Random(seed)
    deltas: list[float] = []
    for _ in range(resamples):
        sampled: list[tuple[date, BlendRow, BlendRow]] = []
        for _ in dates:
            sampled.extend(by_date[rng.choice(dates)])
        count = len(sampled)
        policy = sum(_row_metric(row[1], metric) for row in sampled) / count
        reference = sum(_row_metric(row[2], metric) for row in sampled) / count
        deltas.append(policy - reference)
    deltas.sort()
    return (
        deltas[int(0.025 * len(deltas))],
        deltas[int(0.975 * len(deltas)) - 1],
    )


def _cluster_bootstrap_delta(
    rows: list[WalkForwardRow],
    *,
    policy_index: int,
    reference_index: int,
    metric: str,
    resamples: int = 2000,
    seed: int = 20261111,
) -> tuple[float, float]:
    return _cluster_bootstrap_pair_delta(
        [(row[0], row[policy_index], row[reference_index]) for row in rows],
        metric=metric,
        resamples=resamples,
        seed=seed,
    )


def _print_walk_forward_group(
    label: str,
    rows: list[WalkForwardRow],
    *,
    selected_text: str,
) -> None:
    print(f"\nBLEND walk_forward by {label} selected_weights={selected_text}")
    print("group policy n brier logloss rps ece top1")
    groups: dict[str, list[WalkForwardRow]] = {}
    if label == "regime":
        entropies = [_market_entropy(row[5][0]) for row in rows]
        low, high = _tercile_thresholds(entropies)
        print(
            "regime_split=exploratory_post_hoc thresholds=all_rows bootstrap=date_cluster_2000",
        )
        print(f"regime_entropy_terciles q1={low:.4f} q2={high:.4f}")
        for row, entropy in zip(rows, entropies, strict=True):
            key = "low" if entropy <= low else "mid" if entropy <= high else "high"
            groups.setdefault(key, []).append(row)
    else:
        for row in rows:
            target_date, station = row[0], row[1]
            key = station if label == "station" else target_date.strftime("%Y-%m")
            groups.setdefault(key, []).append(row)
    for key in sorted(groups):
        group = groups[key]
        for policy, index in (("blend", 3), ("nowcast", 4), ("market", 5)):
            scores = _blend_scores([row[index] for row in group])
            print(
                f"{key} {policy} {len(group)} {scores['brier']:.4f} "
                f"{scores['logloss']:.4f} {scores['rps']:.4f} "
                f"{scores['ece']:.4f} {scores['top1']:.4f}",
            )
        if label == "regime":
            market_low, market_high = _cluster_bootstrap_delta(
                group,
                policy_index=3,
                reference_index=5,
                metric="brier",
            )
            nowcast_low, nowcast_high = _cluster_bootstrap_delta(
                group,
                policy_index=3,
                reference_index=4,
                metric="brier",
            )
            print(
                f"{key} brier_delta_vs_market ci95=[{market_low:+.4f},"
                f"{market_high:+.4f}] brier_delta_vs_nowcast ci95=["
                f"{nowcast_low:+.4f},{nowcast_high:+.4f}]",
            )


def _print_nowcast_group(label: str, signals: list[BlendSignal]) -> None:
    """Report production nowcast vs market by a descriptive grouping."""
    print(f"\nNOWCAST by {label} market=normalized_last_trade l2=unavailable")
    print("group policy n brier logloss rps ece top1")
    groups: dict[str, list[BlendSignal]] = {}
    if label == "regime":
        entropies = [_market_entropy(signal[3]) for signal in signals]
        low, high = _tercile_thresholds(entropies)
        print(
            "regime_split=exploratory_post_hoc thresholds=all_rows bootstrap=date_cluster_2000",
        )
        print(f"regime_entropy_terciles q1={low:.4f} q2={high:.4f}")
        for signal, entropy in zip(signals, entropies, strict=True):
            key = "low" if entropy <= low else "mid" if entropy <= high else "high"
            groups.setdefault(key, []).append(signal)
    else:
        for signal in signals:
            key = signal[1] if label == "station" else signal[0].strftime("%Y-%m")
            groups.setdefault(key, []).append(signal)
    for key in sorted(groups):
        group = groups[key]
        for policy, index in (("nowcast", 2), ("market", 3)):
            scores = _blend_scores(
                [(signal[index], signal[4], signal[5]) for signal in group],
            )
            print(
                f"{key} {policy} {len(group)} {scores['brier']:.4f} "
                f"{scores['logloss']:.4f} {scores['rps']:.4f} "
                f"{scores['ece']:.4f} {scores['top1']:.4f}",
            )
        if label == "regime":
            low, high = _cluster_bootstrap_pair_delta(
                [
                    (
                        signal[0],
                        (signal[2], signal[4], signal[5]),
                        (signal[3], signal[4], signal[5]),
                    )
                    for signal in group
                ],
                metric="brier",
            )
            print(
                f"{key} brier_delta_nowcast_vs_market ci95=[{low:+.4f},{high:+.4f}]",
            )


TemperatureRow = tuple[
    date,
    str,
    dict[str, float],
    dict[str, float],
    dict[str, float],
    str,
    tuple[str, ...],
]


def _temperature_rows(
    signals: list[BlendSignal],
    *,
    min_history: int,
) -> tuple[list[TemperatureRow], list[float]]:
    """Temperature-scale each target with a fit from strictly earlier events."""
    rows: list[TemperatureRow] = []
    selected: list[float] = []
    ordered = sorted(signals, key=lambda signal: signal[0])
    for target_date, station, model, market, outcome, labels in ordered:
        prior = [signal for signal in ordered if signal[0] < target_date]
        calibrator = (
            LadderTemperatureCalibrator.fit(
                ((signal[2], signal[4]) for signal in prior),
                min_samples=min_history,
            )
            if len(prior) >= min_history
            else None
        )
        probabilities = calibrator.predict(model) if calibrator is not None else model
        rows.append((target_date, station, model, probabilities, market, outcome, labels))
        selected.append(calibrator.temperature if calibrator is not None else 1.0)
    return rows, selected


def _temperature_scores(
    rows: list[TemperatureRow],
    *,
    policy_index: int = 3,
) -> dict[str, float]:
    scores = _blend_scores(
        [(row[policy_index], row[5], row[6]) for row in rows],
    )
    pairs = [
        (probability, bracket == row[5])
        for row in rows
        for bracket, probability in row[policy_index].items()
    ]
    slope = calibration_slope(pairs)
    scores["slope"] = slope if slope is not None else float("nan")
    return scores


def _print_temperature_groups(rows: list[TemperatureRow], *, label: str) -> None:
    """Report temperature scaling by station, market regime, or date half."""
    print(f"\nTEMPERATURE by {label} bootstrap=date_cluster_2000")
    print("group policy n brier logloss rps ece slope top1")
    groups: dict[str, list[TemperatureRow]] = {}
    if label == "regime":
        entropies = [_market_entropy(row[4]) for row in rows]
        low, high = _tercile_thresholds(entropies)
        print(f"regime_entropy_terciles q1={low:.4f} q2={high:.4f}")
        for row, entropy in zip(rows, entropies, strict=True):
            key = "low" if entropy <= low else "mid" if entropy <= high else "high"
            groups.setdefault(key, []).append(row)
    elif label == "split":
        dates = sorted({row[0] for row in rows})
        split = dates[len(dates) // 2]
        print(f"split_date={split.isoformat()}")
        for row in rows:
            groups.setdefault("early" if row[0] < split else "late", []).append(row)
    else:
        for row in rows:
            groups.setdefault(row[1], []).append(row)
    for key in sorted(groups):
        group = groups[key]
        for policy, index in (("base", 2), ("temperature", 3)):
            scores = _temperature_scores(group, policy_index=index)
            print(
                f"{key} {policy} {len(group)} {scores['brier']:.4f} "
                f"{scores['logloss']:.4f} {scores['rps']:.4f} "
                f"{scores['ece']:.4f} {scores['slope']:.4f} "
                f"{scores['top1']:.4f}",
            )
        for metric in ("brier", "logloss", "rps"):
            low, high = _cluster_bootstrap_pair_delta(
                [
                    (
                        row[0],
                        (row[3], row[5], row[6]),
                        (row[2], row[5], row[6]),
                    )
                    for row in group
                ],
                metric=metric,
            )
            print(
                f"{key} {metric}_delta_temperature_vs_base ci95=[{low:+.4f},{high:+.4f}]",
            )


def _print_temperature(
    signals: list[BlendSignal],
    *,
    min_history: int,
) -> None:
    """Report in-sample and walk-forward ladder temperature scaling."""
    print(
        f"\nNOWCAST temperature min_history={min_history} market=normalized_last_trade",
    )
    rows, selected = _temperature_rows(signals, min_history=min_history)
    print("policy n brier logloss rps ece slope top1")
    if not rows:
        print("base 0 nan nan nan nan nan nan")
        print("walk_forward 0 nan nan nan nan nan nan")
    else:
        for policy, index in (("base", 2), ("walk_forward", 3)):
            scores = _temperature_scores(rows, policy_index=index)
            print(
                f"{policy} {len(rows)} {scores['brier']:.4f} "
                f"{scores['logloss']:.4f} {scores['rps']:.4f} "
                f"{scores['ece']:.4f} {scores['slope']:.4f} "
                f"{scores['top1']:.4f}",
            )
        for metric in ("brier", "logloss", "rps"):
            low, high = _cluster_bootstrap_pair_delta(
                [
                    (
                        row[0],
                        (row[3], row[5], row[6]),
                        (row[2], row[5], row[6]),
                    )
                    for row in rows
                ],
                metric=metric,
            )
            print(
                f"walk_forward {metric}_delta_vs_base ci95=[{low:+.4f},{high:+.4f}]",
            )
    in_sample = LadderTemperatureCalibrator.fit(
        ((signal[2], signal[4]) for signal in signals),
        min_samples=min_history,
    )
    if in_sample is not None:
        in_rows: list[TemperatureRow] = [
            (
                signal[0],
                signal[1],
                signal[2],
                in_sample.predict(signal[2]),
                signal[3],
                signal[4],
                signal[5],
            )
            for signal in signals
        ]
        scores = _temperature_scores(in_rows, policy_index=3)
        print(
            f"in_sample {len(in_rows)} {scores['brier']:.4f} "
            f"{scores['logloss']:.4f} {scores['rps']:.4f} "
            f"{scores['ece']:.4f} {scores['slope']:.4f} "
            f"{scores['top1']:.4f}",
        )
        print(f"in_sample_temperature {in_sample.temperature:.2f}")
    selected_counts: Counter[float] = Counter(round(value, 2) for value in selected)
    selected_text = ",".join(
        f"{value:.2f}:{count}" for value, count in sorted(selected_counts.items())
    )
    print(f"selected_temperatures {selected_text}")
    if rows:
        _print_temperature_groups(rows, label="station")
        _print_temperature_groups(rows, label="regime")
        _print_temperature_groups(rows, label="split")


def _select_shrinkage(
    rows_by_weight: dict[float, list[TemperatureRow]],
    *,
    min_events: int,
    objective: str,
) -> float:
    """Choose the prior-only best shrinkage weight; raw is the fallback."""
    candidates: list[tuple[float, float]] = []
    for weight, rows in rows_by_weight.items():
        if len(rows) < min_events:
            continue
        score = _temperature_scores(rows, policy_index=3)[objective]
        if isfinite(score):
            candidates.append((score, weight))
    return min(candidates)[1] if candidates else 0.0


def _print_calibration_walk_forward(
    signals: list[BlendSignal],
    *,
    min_pairs: int,
    method: str,
    shrinkages: tuple[float, ...] = (1.0,),
    blend_weights: tuple[float, ...] = (),
    select: bool = False,
    select_min_events: int = 30,
    select_objective: str = "brier",
) -> dict[str, object] | None:
    """Report PIT calibration fitted only on earlier closed events."""
    print(
        f"\nNOWCAST calibration_walk_forward method={method} "
        f"min_pairs={min_pairs} shrinkages={shrinkages} "
        "market=normalized_last_trade",
    )
    print("policy n brier logloss rps ece slope top1")
    by_date: dict[date, list[BlendSignal]] = {}
    for signal in signals:
        by_date.setdefault(signal[0], []).append(signal)
    if not by_date:
        print("base 0 nan nan nan nan nan nan")
        for weight in shrinkages:
            print(f"walk_forward_shrink={weight:.2f} 0 nan nan nan nan nan nan")
        return None
    base_rows: list[TemperatureRow] = []
    rows_by_weight: dict[float, list[TemperatureRow]] = {
        weight: [] for weight in shrinkages
    }
    selected_rows: list[TemperatureRow] = []
    selected_weights: list[float] = []
    blend_rows: dict[float, list[TemperatureRow]] = {
        weight: [] for weight in blend_weights
    }
    raw_blend_rows: dict[float, list[TemperatureRow]] = {
        weight: [] for weight in blend_weights
    }
    prior_pairs: list[tuple[float, bool]] = []
    refits = 0
    for target_date in sorted(by_date):
        if len(prior_pairs) < min_pairs:
            calibrator = None
        elif method == "beta":
            calibrator = BetaCalibrator.fit(prior_pairs)
        else:
            calibrator = IsotonicCalibrator.fit(prior_pairs)
        if calibrator is not None:
            refits += 1
        chosen = 0.0
        if select:
            chosen = _select_shrinkage(
                rows_by_weight,
                min_events=select_min_events,
                objective=select_objective,
            )
            selected_weights.append(chosen)
        for _, station, model, market, outcome, labels in by_date[target_date]:
            calibrated = (
                calibrate_probabilities(model, calibrator)
                if calibrator is not None
                else model
            )
            base_rows.append(
                (target_date, station, model, model, market, outcome, labels),
            )
            if select:
                selected_probabilities = shrink_probabilities(
                    calibrated,
                    model,
                    weight=chosen,
                )
                selected_rows.append(
                    (
                        target_date,
                        station,
                        model,
                        selected_probabilities,
                        market,
                        outcome,
                        labels,
                    ),
                )
            blend_base = shrink_probabilities(
                calibrated,
                model,
                weight=shrinkages[0],
            )
            for market_weight in blend_weights:
                blended = _logit_blend(
                    blend_base,
                    market,
                    market_weight=market_weight,
                )
                raw_blended = _logit_blend(
                    model,
                    market,
                    market_weight=market_weight,
                )
                if blended is not None and raw_blended is not None:
                    blend_rows[market_weight].append(
                        (
                            target_date,
                            station,
                            blend_base,
                            blended,
                            market,
                            outcome,
                            labels,
                        ),
                    )
                    raw_blend_rows[market_weight].append(
                        (
                            target_date,
                            station,
                            raw_blended,
                            raw_blended,
                            market,
                            outcome,
                            labels,
                        ),
                    )
            for weight in shrinkages:
                probabilities = shrink_probabilities(
                    calibrated,
                    model,
                    weight=weight,
                )
                rows_by_weight[weight].append(
                    (
                        target_date,
                        station,
                        model,
                        probabilities,
                        market,
                        outcome,
                        labels,
                    ),
                )
        for _, _, model, _, outcome, _ in by_date[target_date]:
            prior_pairs.extend(
                (probability, label == outcome)
                for label, probability in model.items()
            )
    report: dict[str, object] = {
        "method": method,
        "min_pairs": min_pairs,
        "refits": refits,
        "pairs": len(prior_pairs),
        "shrinkages": list(shrinkages),
    }
    base_scores = _temperature_scores(base_rows, policy_index=2)
    base_report = {
        key: value if isfinite(value) else None
        for key, value in base_scores.items()
    }
    report["base"] = base_report
    print(
        f"base {len(base_rows)} {base_scores['brier']:.4f} "
        f"{base_scores['logloss']:.4f} {base_scores['rps']:.4f} "
        f"{base_scores['ece']:.4f} {base_scores['slope']:.4f} "
        f"{base_scores['top1']:.4f}",
    )
    weight_reports: dict[str, object] = {}
    for weight in shrinkages:
        rows = rows_by_weight[weight]
        if not rows:
            continue
        scores = _temperature_scores(rows, policy_index=3)
        sanitized = {
            key: value if isfinite(value) else None
            for key, value in scores.items()
        }
        label = (
            "walk_forward"
            if len(shrinkages) == 1 and weight == 1.0
            else f"walk_forward_shrink={weight:.2f}"
        )
        print(
            f"{label} {len(rows)} {scores['brier']:.4f} "
            f"{scores['logloss']:.4f} {scores['rps']:.4f} "
            f"{scores['ece']:.4f} {scores['slope']:.4f} "
            f"{scores['top1']:.4f}",
        )
        deltas: dict[str, list[float]] = {}
        for metric in ("brier", "logloss", "rps"):
            low, high = _cluster_bootstrap_pair_delta(
                [
                    (
                        row[0],
                        (row[3], row[5], row[6]),
                        (row[2], row[5], row[6]),
                    )
                    for row in rows
                ],
                metric=metric,
            )
            deltas[f"{metric}_delta_ci95"] = [low, high]
            print(
                f"{label} {metric}_delta_vs_base ci95=[{low:+.4f},{high:+.4f}]",
            )
        weight_reports[f"{weight:.2f}"] = {
            "metrics": sanitized,
            "deltas": deltas,
        }
        if len(shrinkages) == 1 and weight == 1.0:
            report["walk_forward"] = sanitized
            report.update(deltas)
    if len(shrinkages) > 1:
        report["weights"] = weight_reports
    blend_reports: dict[str, object] = {}
    for market_weight in blend_weights:
        blended_rows = blend_rows[market_weight]
        if not blended_rows:
            continue
        scores = _temperature_scores(blended_rows, policy_index=3)
        sanitized = {
            key: value if isfinite(value) else None
            for key, value in scores.items()
        }
        label = (
            f"calibrated_shrink={shrinkages[0]:.2f}_blend_w={market_weight:.2f}"
        )
        print(
            f"{label} {len(blended_rows)} {scores['brier']:.4f} "
            f"{scores['logloss']:.4f} {scores['rps']:.4f} "
            f"{scores['ece']:.4f} {scores['slope']:.4f} "
            f"{scores['top1']:.4f}",
        )
        deltas: dict[str, list[float]] = {}
        for metric in ("brier", "logloss", "rps"):
            low, high = _cluster_bootstrap_pair_delta(
                [
                    (
                        row[0],
                        (row[3], row[5], row[6]),
                        (row[2], row[5], row[6]),
                    )
                    for row in blended_rows
                ],
                metric=metric,
            )
            deltas[f"{metric}_delta_ci95"] = [low, high]
            print(
                f"{label} {metric}_delta_vs_calibrated ci95=[{low:+.4f},{high:+.4f}]",
            )
        raw_rows = raw_blend_rows[market_weight]
        if raw_rows:
            raw_scores = _temperature_scores(raw_rows, policy_index=2)
            raw_label = f"raw_blend_w={market_weight:.2f}"
            print(
                f"{raw_label} {len(raw_rows)} {raw_scores['brier']:.4f} "
                f"{raw_scores['logloss']:.4f} {raw_scores['rps']:.4f} "
                f"{raw_scores['ece']:.4f} {raw_scores['slope']:.4f} "
                f"{raw_scores['top1']:.4f}",
            )
            if len(blended_rows) != len(raw_rows):
                raise RuntimeError(
                    "calibrated and raw blend rows diverged: "
                    f"{len(blended_rows)} vs {len(raw_rows)}",
                )
            raw_deltas: dict[str, list[float]] = {}
            for metric in ("brier", "logloss", "rps"):
                low, high = _cluster_bootstrap_pair_delta(
                    [
                        (
                            row[0],
                            (row[3], row[5], row[6]),
                            (raw[2], raw[5], raw[6]),
                        )
                        for row, raw in zip(
                            blended_rows,
                            raw_rows,
                            strict=True,
                        )
                    ],
                    metric=metric,
                )
                raw_deltas[f"{metric}_delta_ci95"] = [low, high]
                print(
                    f"{label} {metric}_delta_vs_raw_blend ci95="
                    f"[{low:+.4f},{high:+.4f}]",
                )
            raw_report = {
                key: value if isfinite(value) else None
                for key, value in raw_scores.items()
            }
        else:
            raw_report = None
            raw_deltas = {}
        blend_reports[f"{market_weight:.2f}"] = {
            "metrics": sanitized,
            "deltas": deltas,
            "raw_blend": raw_report,
            "delta_vs_raw_blend": raw_deltas,
        }
    if blend_reports:
        report["calibration_blend"] = blend_reports
    if select and selected_rows:
        selected_scores = _temperature_scores(selected_rows, policy_index=3)
        selected_report = {
            key: value if isfinite(value) else None
            for key, value in selected_scores.items()
        }
        report["selected"] = selected_report
        print(
            f"selected {len(selected_rows)} {selected_scores['brier']:.4f} "
            f"{selected_scores['logloss']:.4f} {selected_scores['rps']:.4f} "
            f"{selected_scores['ece']:.4f} {selected_scores['slope']:.4f} "
            f"{selected_scores['top1']:.4f}",
        )
        deltas: dict[str, list[float]] = {}
        for metric in ("brier", "logloss", "rps"):
            low, high = _cluster_bootstrap_pair_delta(
                [
                    (
                        row[0],
                        (row[3], row[5], row[6]),
                        (row[2], row[5], row[6]),
                    )
                    for row in selected_rows
                ],
                metric=metric,
            )
            deltas[f"{metric}_delta_ci95"] = [low, high]
            print(
                f"selected {metric}_delta_vs_base ci95=[{low:+.4f},{high:+.4f}]",
            )
        report["selected_deltas"] = deltas
        counts = Counter(round(weight, 2) for weight in selected_weights)
        report["selected_weights"] = {
            f"{weight:.2f}": count for weight, count in sorted(counts.items())
        }
        print(
            "selected_weights "
            + ",".join(
                f"{weight:.2f}:{count}" for weight, count in sorted(counts.items())
            ),
        )
    print(f"refits={refits} pairs={len(prior_pairs)}")
    return report
def _print_walk_forward_blend(
    signals: list[BlendSignal],
    weights: tuple[float, ...],
    *,
    min_history: int,
    objective: str,
    group_by: str | None = None,
) -> None:
    """Select the blend weight only from events strictly before each target date."""
    print(
        f"\nBLEND walk_forward min_history={min_history} objective={objective} "
        "market=normalized_last_trade l2=unavailable",
    )
    rows = _walk_forward_rows(
        signals,
        weights,
        min_history=min_history,
        objective=objective,
    )
    print("policy n brier logloss rps ece top1")
    if not rows:
        print("blend 0 nan nan nan nan nan")
        print("nowcast 0 nan nan nan nan nan")
        print("market 0 nan nan nan nan nan")
        print("selected_weights {}")
        return
    for policy, index in (("blend", 3), ("nowcast", 4), ("market", 5)):
        scores = _blend_scores([row[index] for row in rows])
        print(
            f"{policy} {len(rows)} {scores['brier']:.4f} "
            f"{scores['logloss']:.4f} {scores['rps']:.4f} "
            f"{scores['ece']:.4f} {scores['top1']:.4f}",
        )
    selected_weights: Counter[float] = Counter(row[2] for row in rows)
    selected_text = ",".join(
        f"{weight:.2f}:{count}" for weight, count in sorted(selected_weights.items())
    )
    print(f"selected_weights {selected_text}")
    if group_by is not None:
        _print_walk_forward_group(group_by, rows, selected_text=selected_text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--start", type=_parse_date, required=True)
    parser.add_argument("--end", type=_parse_date, required=True)
    parser.add_argument("--cutoff-hour", type=int, default=6)
    parser.add_argument(
        "--nowcast-cutoff",
        type=int,
        default=None,
        help="optional local hour for a METAR nowcast comparison",
    )
    parser.add_argument("--nowcast-late-high-hour", type=int, default=15)
    parser.add_argument("--model", default="gfs_seamless")
    parser.add_argument("--lead-days", type=int, default=1)
    parser.add_argument("--min-samples", type=int, default=30)
    parser.add_argument(
        "--smoothing",
        type=float,
        default=None,
        help=(
            "Laplace pseudo-count on the empirical ladder (default: 1.0, or 0 "
            "with --ladder-floor)"
        ),
    )
    parser.add_argument(
        "--ladder-floor",
        type=float,
        default=None,
        help=(
            "epsilon probability floor with no pseudo-count: "
            "max(count/N, floor) renormalized; mutually exclusive with --smoothing > 0 "
        ),
    )
    parser.add_argument(
        "--distribution",
        choices=("empirical", "student_t"),
        default="empirical",
        help="deterministic-baseline residual distribution",
    )
    parser.add_argument(
        "--student-t-df",
        type=float,
        default=5.0,
        help="degrees of freedom for --distribution student_t",
    )
    parser.add_argument(
        "--student-t-halflife-days",
        type=float,
        default=180.0,
        help="EWMA half-life for the Student-t bias state",
    )
    parser.add_argument(
        "--student-t-min-samples",
        type=int,
        default=60,
        help="minimum samples per Student-t residual group",
    )
    parser.add_argument(
        "--max-price-age-min",
        type=float,
        default=360.0,
        help="skip a ladder if its oldest last trade is older than this many minutes",
    )
    parser.add_argument("--cities", default=",".join(SHORTLIST))
    parser.add_argument(
        "--by-station",
        action="store_true",
        help="print pooled metrics by station",
    )
    parser.add_argument(
        "--label-pit",
        action="store_true",
        help="fit the baseline only on labels available at the cutoff",
    )
    parser.add_argument(
        "--economic",
        action="store_true",
        help="evaluate one conservative YES trade per event",
    )
    parser.add_argument(
        "--bootstrap-seed",
        type=int,
        default=20261111,
        help="seed for the economic P&L date-cluster bootstrap (default: 20261111)",
    )
    parser.add_argument(
        "--economic-walk-forward",
        action="store_true",
        help=(
            "compound the selected economic trades chronologically with a "
            "daily capital budget (requires --economic)"
        ),
    )
    parser.add_argument(
        "--walk-forward-bankroll",
        type=float,
        default=1000.0,
        help="starting bankroll for --economic-walk-forward (default: 1000)",
    )
    parser.add_argument(
        "--walk-forward-fraction",
        type=float,
        default=0.1,
        help="fraction of start-of-day bankroll risked per date (default: 0.1)",
    )
    parser.add_argument(
        "--walk-forward-max-daily-loss",
        type=float,
        default=None,
        help="stop after a day losing this fraction of its start bankroll",
    )
    parser.add_argument(
        "--walk-forward-max-drawdown",
        type=float,
        default=None,
        help="stop after this peak-to-trough equity drawdown fraction",
    )
    parser.add_argument(
        "--economic-stress",
        action="store_true",
        help=(
            "print capital-path perturbations (drop latest date, invert "
            "outcomes, halve daily budget) plus a stale-quote filter at half "
            "of --max-price-age-min (requires --economic-walk-forward)"
        ),
    )
    parser.add_argument(
        "--economic-lcb",
        action="store_true",
        help="select nowcast trades on the Wilson lower bound, not point p",
    )
    parser.add_argument(
        "--economic-sweep",
        action="store_true",
        help="report an economic sensitivity grid instead of a single configuration",
    )
    parser.add_argument(
        "--report-json",
        default=None,
        help="write a machine-readable Gate G3 report to this path",
    )
    parser.add_argument(
        "--sweep-spread-cents",
        default="0,2,5,10",
        help="comma-separated spread grid for --economic-sweep (default: 0,2,5,10)",
    )
    parser.add_argument(
        "--sweep-fee-rates",
        default="0.05",
        help="comma-separated fee-rate grid for --economic-sweep (default: 0.05)",
    )
    parser.add_argument(
        "--sweep-min-edges",
        default="0,0.02,0.05,0.10",
        help="comma-separated min-edge grid for --economic-sweep",
    )
    parser.add_argument(
        "--min-edge",
        type=float,
        default=0.05,
        help="minimum net edge after fill and fee (default: 0.05)",
    )
    parser.add_argument(
        "--spread-cents",
        type=float,
        default=2.0,
        help="add this many cents to the market probability as fill (default: 2)",
    )
    parser.add_argument(
        "--fee-rate",
        type=float,
        default=0.05,
        help="taker fee rate in fee = rate * p * (1-p) (default: 0.05)",
    )
    parser.add_argument(
        "--nautilus",
        action="store_true",
        help="also replay each economic trade through the in-repo fill/settlement engine",
    )
    parser.add_argument(
        "--fill-engine",
        action="store_true",
        help="alias for --nautilus (in-repo fill/settlement engine)",
    )
    parser.add_argument(
        "--nautilus-quantity",
        type=Decimal,
        default=Decimal("5"),
        help="shares per Nautilus replay (default: 5)",
    )
    parser.add_argument(
        "--price-lag-sec",
        type=float,
        default=0.0,
        help="query prices this many seconds before the cutoff (default: 0)",
    )
    parser.add_argument(
        "--kinds",
        default="highest",
        help="comma-separated highest/lowest (default: highest)",
    )
    parser.add_argument(
        "--blend-weights",
        default="",
        help=(
            "comma-separated market weights for a logit model-market blend "
            "(requires --nowcast-cutoff)"
        ),
    )
    parser.add_argument(
        "--blend-min-history",
        type=int,
        default=30,
        help="events required before walk-forward blend weight selection",
    )
    parser.add_argument(
        "--blend-objective",
        choices=("brier", "logloss", "rps"),
        default="brier",
        help="prior-only objective for walk-forward blend weight selection",
    )
    parser.add_argument(
        "--blend-group",
        choices=("station", "month", "regime"),
        default=None,
        help=(
            "also report walk-forward metrics by station, target month, or "
            "market-entropy regime tercile"
        ),
    )
    parser.add_argument(
        "--nowcast-group",
        choices=("station", "month", "regime"),
        default=None,
        help=(
            "also report production nowcast vs market by station, target "
            "month, or market-entropy regime tercile"
        ),
    )
    parser.add_argument(
        "--nowcast-temperature",
        action="store_true",
        help=(
            "report walk-forward ladder temperature scaling of the nowcast "
            "(requires --nowcast-cutoff; diagnostic, not promotion)"
        ),
    )
    parser.add_argument(
        "--nowcast-calibration-walk-forward",
        action="store_true",
        help=(
            "report PIT isotonic calibration of the nowcast on closed market "
            "ladders (requires --nowcast-cutoff; diagnostic, not promotion)"
        ),
    )
    parser.add_argument(
        "--temperature-min-history",
        type=int,
        default=30,
        help="prior events required before temperature selection (default: 30)",
    )
    parser.add_argument(
        "--calibration-artifact-out",
        type=Path,
        default=None,
        help=(
            "write and register a nowcast calibrator fitted on closed market "
            "ladders (requires --nowcast-cutoff)"
        ),
    )
    parser.add_argument(
        "--calibration-model-version",
        default=None,
        help="registry version for --calibration-artifact-out",
    )
    parser.add_argument(
        "--calibration-method",
        choices=("isotonic", "beta"),
        default="isotonic",
        help=(
            "calibration map for --calibration-artifact-out and "
            "--nowcast-calibration-walk-forward"
        ),
    )
    parser.add_argument(
        "--calibration-min-pairs",
        type=int,
        default=500,
        help="minimum bracket pairs for --calibration-artifact-out",
    )
    parser.add_argument(
        "--calibration-shrinkage",
        type=float,
        nargs="+",
        default=[1.0],
        help=(
            "blend calibrated ladder toward raw (0=raw, 1=calibrated); "
            "diagnostic or artifact weight"
        ),
    )
    parser.add_argument(
        "--calibration-shrinkage-select",
        action="store_true",
        help=(
            "choose the shrinkage weight on prior dates only before scoring "
            "each date (requires multiple --calibration-shrinkage weights)"
        ),
    )
    parser.add_argument(
        "--calibration-shrinkage-min-events",
        type=int,
        default=30,
        help="prior events required before shrinkage selection (default: 30)",
    )
    parser.add_argument(
        "--calibration-shrinkage-objective",
        choices=("brier", "logloss", "rps"),
        default="brier",
        help="prior-only objective for shrinkage selection (default: brier)",
    )
    parser.add_argument(
        "--calibration-blend-weights",
        default="",
        help=(
            "comma-separated market weights to blend AFTER calibration; "
            "diagnostic, requires --nowcast-calibration-walk-forward"
        ),
    )
    args = parser.parse_args()

    try:
        calibration_blend_weights = tuple(
            float(value)
            for value in args.calibration_blend_weights.split(",")
            if value.strip()
        )
    except ValueError:
        parser.error("--calibration-blend-weights must be comma-separated numbers")
    if any(
        not 0.0 <= weight <= 1.0 for weight in calibration_blend_weights
    ):
        parser.error("--calibration-blend-weights must be in [0, 1]")
    if calibration_blend_weights and not args.nowcast_calibration_walk_forward:
        parser.error(
            "--calibration-blend-weights requires "
            "--nowcast-calibration-walk-forward",
        )
    shrinkages = tuple(dict.fromkeys(args.calibration_shrinkage))
    if any(not 0.0 <= weight <= 1.0 for weight in shrinkages):
        parser.error("--calibration-shrinkage weights must be in [0, 1]")
    if calibration_blend_weights and len(shrinkages) > 1:
        parser.error(
            "--calibration-blend-weights accepts one --calibration-shrinkage weight",
        )
    if args.calibration_shrinkage_select and not args.nowcast_calibration_walk_forward:
        parser.error(
            "--calibration-shrinkage-select requires "
            "--nowcast-calibration-walk-forward",
        )
    if args.calibration_shrinkage_select and len(shrinkages) < 2:
        parser.error(
            "--calibration-shrinkage-select requires at least two weights",
        )
    if args.calibration_shrinkage_select and args.calibration_artifact_out is not None:
        parser.error(
            "--calibration-shrinkage-select is diagnostic; write one fixed weight",
        )
    if args.calibration_shrinkage_min_events < 1:
        parser.error("--calibration-shrinkage-min-events must be positive")
    if len(shrinkages) > 1 and args.calibration_artifact_out is not None:
        parser.error(
            "--calibration-shrinkage accepts one weight when writing an artifact",
        )
    if len(shrinkages) > 1 and not args.nowcast_calibration_walk_forward:
        parser.error(
            "multiple --calibration-shrinkage weights require "
            "--nowcast-calibration-walk-forward",
        )
    if (
        shrinkages[0] != 1.0
        and not args.nowcast_calibration_walk_forward
        and args.calibration_artifact_out is None
    ):
        parser.error(
            "--calibration-shrinkage requires "
            "--nowcast-calibration-walk-forward or --calibration-artifact-out",
        )
    args.calibration_shrinkage = shrinkages
    if not 0 <= args.cutoff_hour <= 23:
        parser.error("--cutoff-hour must be in 0..23")
    if args.nowcast_cutoff is not None and not 0 <= args.nowcast_cutoff <= 23:
        parser.error("--nowcast-cutoff must be in 0..23")
    if not 0 <= args.nowcast_late_high_hour <= 23:
        parser.error("--nowcast-late-high-hour must be in 0..23")
    if args.lead_days < 1:
        parser.error("--lead-days must be positive")
    if args.min_samples < 1:
        parser.error("--min-samples must be positive")
    if args.ladder_floor is not None and args.ladder_floor <= 0:
        parser.error("--ladder-floor must be positive")
    if args.smoothing is None:
        args.smoothing = 0.0 if args.ladder_floor is not None else 1.0
    if args.smoothing < 0:
        parser.error("--smoothing must be non-negative")
    if args.ladder_floor is not None and args.smoothing > 0:
        parser.error("--ladder-floor cannot be combined with --smoothing > 0")
    if args.ladder_floor is not None and args.distribution == "student_t":
        parser.error("--ladder-floor does not support --distribution student_t")
    if args.student_t_df <= 2:
        parser.error("--student-t-df must be greater than 2")
    if args.student_t_halflife_days <= 0:
        parser.error("--student-t-halflife-days must be positive")
    if args.student_t_min_samples < 1:
        parser.error("--student-t-min-samples must be positive")
    if (args.calibration_artifact_out is None) != (args.calibration_model_version is None):
        parser.error(
            "--calibration-artifact-out and --calibration-model-version must be used together",
        )
    if args.calibration_model_version is not None and not args.calibration_model_version.strip():
        parser.error("--calibration-model-version must be non-empty")
    if args.calibration_artifact_out is not None:
        if args.nowcast_cutoff is None:
            parser.error("--calibration-artifact-out requires --nowcast-cutoff")
        if args.end >= FORWARD_TEST_START:
            parser.error(
                "--calibration-artifact-out requires --end before the forward "
                f"holdout ({FORWARD_TEST_START.isoformat()})",
            )
    if args.calibration_min_pairs < 1:
        parser.error("--calibration-min-pairs must be positive")
    if args.distribution != "empirical" and args.nowcast_cutoff is not None:
        parser.error("--distribution student_t does not support --nowcast-cutoff")
    if args.max_price_age_min <= 0:
        parser.error("--max-price-age-min must be positive")
    if args.min_edge < 0:
        parser.error("--min-edge must be non-negative")
    if args.spread_cents < 0:
        parser.error("--spread-cents must be non-negative")
    if args.fee_rate < 0:
        parser.error("--fee-rate must be non-negative")
    if args.price_lag_sec < 0:
        parser.error("--price-lag-sec must be non-negative")
    try:
        blend_weights = tuple(
            float(value) for value in args.blend_weights.split(",") if value.strip()
        )
    except ValueError:
        parser.error("--blend-weights must be comma-separated numbers")
    if any(not 0.0 <= weight <= 1.0 for weight in blend_weights):
        parser.error("--blend-weights must be in [0, 1]")
    if args.blend_min_history < 1:
        parser.error("--blend-min-history must be positive")
    if blend_weights and args.nowcast_cutoff is None:
        parser.error("--blend-weights requires --nowcast-cutoff")
    if args.nowcast_group and args.nowcast_cutoff is None:
        parser.error("--nowcast-group requires --nowcast-cutoff")
    if args.nowcast_temperature and args.nowcast_cutoff is None:
        parser.error("--nowcast-temperature requires --nowcast-cutoff")
    if (
        args.nowcast_calibration_walk_forward
        and args.nowcast_cutoff is None
    ):
        parser.error(
            "--nowcast-calibration-walk-forward requires --nowcast-cutoff",
        )
    if args.temperature_min_history < 1:
        parser.error("--temperature-min-history must be positive")
    if args.fill_engine:
        args.nautilus = True
    if args.nautilus and not args.economic:
        parser.error("--nautilus requires --economic")
    if args.economic_walk_forward and not args.economic:
        parser.error("--economic-walk-forward requires --economic")
    if args.economic_stress and not args.economic_walk_forward:
        parser.error("--economic-stress requires --economic-walk-forward")
    if args.walk_forward_bankroll <= 0:
        parser.error("--walk-forward-bankroll must be positive")
    if not 0.0 < args.walk_forward_fraction <= 1.0:
        parser.error("--walk-forward-fraction must be in (0, 1]")
    if args.walk_forward_max_daily_loss is not None and not (
        0.0 < args.walk_forward_max_daily_loss <= 1.0
    ):
        parser.error("--walk-forward-max-daily-loss must be in (0, 1]")
    if args.walk_forward_max_drawdown is not None and not (
        0.0 < args.walk_forward_max_drawdown <= 1.0
    ):
        parser.error("--walk-forward-max-drawdown must be in (0, 1]")
    if args.nautilus_quantity <= 0:
        parser.error("--nautilus-quantity must be positive")
    try:
        sweep_spreads = tuple(
            float(value) for value in args.sweep_spread_cents.split(",") if value.strip()
        )
        sweep_fee_rates = tuple(
            float(value) for value in args.sweep_fee_rates.split(",") if value.strip()
        )
        sweep_min_edges = tuple(
            float(value) for value in args.sweep_min_edges.split(",") if value.strip()
        )
    except ValueError:
        parser.error("sweep grids must be comma-separated numbers")
    if not sweep_spreads or not sweep_fee_rates or not sweep_min_edges:
        parser.error("sweep grids must not be empty")
    if any(value < 0 for value in sweep_spreads):
        parser.error("--sweep-spread-cents must be non-negative")
    if any(value < 0 for value in sweep_fee_rates):
        parser.error("--sweep-fee-rates must be non-negative")
    if any(value < 0 for value in sweep_min_edges):
        parser.error("--sweep-min-edges must be non-negative")
    cities = {city.strip() for city in args.cities.split(",") if city.strip()}
    kinds = {kind.strip() for kind in args.kinds.split(",") if kind.strip()}
    invalid = kinds - {"highest", "lowest"}
    if invalid:
        parser.error(f"invalid kinds: {sorted(invalid)}")
    if args.end < args.start:
        parser.error("--end must be on or after --start")

    rows: list[tuple[object, ...]] = []
    nowcast_rows: list[tuple[object, ...]] = []
    economic_baseline: list[EconomicRow] = []
    economic_nowcast: list[EconomicRow] = []
    economic_baseline_report: dict[str, object] | None = None
    economic_nowcast_report: dict[str, object] | None = None
    walk_forward_baseline_report: dict[str, object] | None = None
    walk_forward_nowcast_report: dict[str, object] | None = None
    stress_baseline_report: list[dict[str, object]] | None = None
    stress_nowcast_report: list[dict[str, object]] | None = None
    stale_baseline_report: dict[str, object] | None = None
    stale_nowcast_report: dict[str, object] | None = None
    g2_baseline_report: dict[str, object] | None = None
    g2_nowcast_report: dict[str, object] | None = None
    nowcast_calibration_wf_report: dict[str, object] | None = None
    economic_baseline_signals: list[tuple[str, dict[str, float], dict[str, float], str]] = []
    economic_nowcast_signals: list[tuple[str, dict[str, float], dict[str, float], str]] = []
    baseline_rps: list[float] = []
    baseline_market_rps: list[float] = []
    baseline_calibration_pairs: list[tuple[float, bool]] = []
    baseline_market_calibration_pairs: list[tuple[float, bool]] = []
    nowcast_rps: list[float] = []
    nowcast_market_rps: list[float] = []
    nowcast_signals: list[
        tuple[date, str, dict[str, float], dict[str, float], str, tuple[str, ...]]
    ] = []
    nowcast_calibration_pairs: list[tuple[float, bool]] = []
    nowcast_calibration_cutoff: date | None = None
    nowcast_market_calibration_pairs: list[tuple[float, bool]] = []
    supported_winning_logloss: list[float] = []
    zero_support_winning_logloss: list[float] = []
    economic_enabled = args.economic or args.economic_sweep
    economic_baseline_events: Counter[str] = Counter()
    economic_nowcast_events: Counter[str] = Counter()
    nautilus_baseline: list[tuple[float, float, bool]] = []
    nautilus_nowcast: list[tuple[float, float, bool]] = []
    skipped = 0
    skipped_nowcast = 0
    stale_price_skips = 0
    station_mismatch_skips = 0
    with PostgresStore(args.dsn) as store:
        nowcast_samples: dict[
            tuple[str, date, SettlementStatistic],
            ForecastSample,
        ] = {}
        if args.nowcast_cutoff is not None:
            stations = {
                station.station_id: station
                for station in all_stations()
                if station.venue is Venue.POLYMARKET_GLOBAL and station.slug_city in cities
            }
            base_samples = store.training_samples(
                model=args.model,
                lead_days=args.lead_days,
            )
            nowcast_samples = _build_nowcast_samples(
                store,
                base_samples,
                cutoff_hour=args.nowcast_cutoff,
                late_high_hour=args.nowcast_late_high_hour,
                stations=stations,
            )
            nowcast_anchors = {key: sample.forecast_f for key, sample in nowcast_samples.items()}
        for catalog in select_preferred_catalogs(build_catalogs(store.latest_events(active=True))):
            ref = catalog.ref
            if (
                not catalog.event.closed
                or not args.start <= ref.date <= args.end
                or ref.city_slug not in cities
                or ref.kind not in kinds
            ):
                continue
            resolution_icao = catalog.resolution_icao
            if resolution_icao and resolution_icao != catalog.station.icao:
                station_mismatch_skips += 1
                skipped += 1
                continue
            if catalog.errors:
                skipped += 1
                continue
            brackets_count = len(catalog.brackets)
            if (
                args.ladder_floor is not None
                and brackets_count
                and args.ladder_floor >= 1 / brackets_count
            ):
                print(
                    f"--ladder-floor {args.ladder_floor} must be < 1/{brackets_count} "
                    f"for the {brackets_count}-bracket ladder of "
                    f"{catalog.station.icao} {ref.date.isoformat()}",
                )
                return 2
            outcome = _resolved_outcome(catalog)
            if outcome is None:
                skipped += 1
                continue
            cutoff = _cutoff_utc(ref.date, args.cutoff_hour, catalog.station.timezone)
            price_cutoff = cutoff - timedelta(seconds=args.price_lag_sec)
            market = _market_ladder(store, catalog, price_cutoff)
            if market is None:
                skipped += 1
                continue
            market_probs, raw_sum, price_age_min, market_raw_probs = market
            if price_age_min > args.max_price_age_min:
                stale_price_skips += 1
                skipped += 1
                continue
            model_probs = _model_ladder(
                store,
                catalog,
                model=args.model,
                lead_days=args.lead_days,
                min_samples=args.min_samples,
                smoothing=args.smoothing,
                ladder_floor=args.ladder_floor,
                label_as_of=cutoff if args.label_pit else None,
                distribution=args.distribution,
                student_t_df=args.student_t_df,
                student_t_halflife_days=args.student_t_halflife_days,
                student_t_min_samples=args.student_t_min_samples,
            )
            if model_probs is None:
                skipped += 1
                continue
            market_by_label = {item.bracket.label: item for item in catalog.markets}
            market_brier, market_logloss, market_top1 = _scores(market_probs, outcome)
            model_brier, model_logloss, model_top1 = _scores(model_probs, outcome)
            labels = tuple(item.bracket.label for item in catalog.markets)
            if outcome in labels:
                baseline_rps.append(
                    ranked_probability_score(model_probs, outcome, labels),
                )
                baseline_market_rps.append(
                    ranked_probability_score(market_probs, outcome, labels),
                )
                baseline_calibration_pairs.extend(
                    (probability, label == outcome) for label, probability in model_probs.items()
                )
                baseline_market_calibration_pairs.extend(
                    (probability, label == outcome) for label, probability in market_probs.items()
                )
            if economic_enabled:
                economic_baseline_events[catalog.station.icao] += 1
                if args.economic_sweep:
                    economic_baseline_signals.append(
                        (catalog.station.icao, model_probs, market_raw_probs, outcome),
                    )
                if args.economic:
                    trade = select_trade(
                        model_probs,
                        market_raw_probs,
                        outcome,
                        min_edge=args.min_edge,
                        spread=args.spread_cents / 100.0,
                        fee_rate=args.fee_rate,
                    )
                    if trade is not None:
                        economic_baseline.append(
                            EconomicRow(ref.date, catalog.station.icao, trade, price_age_min)
                        )
                        if args.nautilus:
                            item = market_by_label.get(trade.bracket)
                            if item is not None:
                                replayed = _replay_trade_nautilus(
                                    item,
                                    fill=trade.fill,
                                    quote_ts=price_cutoff,
                                    quantity=args.nautilus_quantity,
                                    fee_rate=args.fee_rate,
                                    won=trade.won,
                                    description=trade.bracket,
                                )
                                if replayed is not None:
                                    engine_pnl, won = replayed
                                    nautilus_baseline.append(
                                        (
                                            engine_pnl,
                                            trade.pnl * float(args.nautilus_quantity),
                                            won,
                                        ),
                                    )
            rows.append(
                (
                    ref.date.isoformat(),
                    catalog.station.icao,
                    ref.kind,
                    outcome,
                    raw_sum,
                    model_brier,
                    market_brier,
                    model_logloss,
                    market_logloss,
                    model_top1,
                    market_top1,
                ),
            )
            if args.nowcast_cutoff is not None:
                nowcast_cutoff = _cutoff_utc(
                    ref.date,
                    args.nowcast_cutoff,
                    catalog.station.timezone,
                )
                nowcast_price_cutoff = nowcast_cutoff - timedelta(
                    seconds=args.price_lag_sec,
                )
                nowcast_market = _market_ladder(store, catalog, nowcast_price_cutoff)
                event_nowcast_samples = nowcast_samples
                if args.label_pit:
                    train_samples = store.training_samples(
                        model=args.model,
                        lead_days=args.lead_days,
                        end=ref.date - timedelta(days=1),
                        label_as_of=nowcast_cutoff,
                    )
                    target_samples = store.training_samples(
                        model=args.model,
                        lead_days=args.lead_days,
                        start=ref.date,
                        end=ref.date,
                    )
                    event_nowcast_samples = _build_nowcast_samples(
                        store,
                        [*train_samples, *target_samples],
                        cutoff_hour=args.nowcast_cutoff,
                        late_high_hour=args.nowcast_late_high_hour,
                        stations=stations,
                        anchors=nowcast_anchors,
                    )
                nowcast_ladder = _nowcast_ladder(
                    event_nowcast_samples,
                    catalog,
                    min_samples=args.min_samples,
                    smoothing=args.smoothing,
                    ladder_floor=args.ladder_floor,
                )
                if nowcast_market is None or nowcast_ladder is None:
                    skipped_nowcast += 1
                    continue
                nowcast_probs, nowcast_lcb, nowcast_counts = nowcast_ladder
                nowcast_market_probs, nowcast_raw_sum, nowcast_price_age, nowcast_market_raw = (
                    nowcast_market
                )
                if nowcast_price_age > args.max_price_age_min:
                    stale_price_skips += 1
                    skipped_nowcast += 1
                    continue
                nowcast_brier, nowcast_logloss, nowcast_top1 = _scores(
                    nowcast_probs,
                    outcome,
                )
                market_now_brier, market_now_logloss, market_now_top1 = _scores(
                    nowcast_market_probs,
                    outcome,
                )
                if outcome in labels:
                    nowcast_rps.append(
                        ranked_probability_score(nowcast_probs, outcome, labels),
                    )
                    nowcast_market_rps.append(
                        ranked_probability_score(nowcast_market_probs, outcome, labels),
                    )
                    nowcast_calibration_pairs.extend(
                        (probability, label == outcome)
                        for label, probability in nowcast_probs.items()
                    )
                    nowcast_calibration_cutoff = (
                        ref.date
                        if nowcast_calibration_cutoff is None
                        else max(nowcast_calibration_cutoff, ref.date)
                    )
                    nowcast_market_calibration_pairs.extend(
                        (probability, label == outcome)
                        for label, probability in nowcast_market_probs.items()
                    )
                    nowcast_signals.append(
                        (
                            ref.date,
                            catalog.station.icao,
                            nowcast_probs,
                            nowcast_market_probs,
                            outcome,
                            labels,
                        ),
                    )
                    if nowcast_counts.get(outcome, 0) > 0:
                        supported_winning_logloss.append(nowcast_logloss)
                    else:
                        zero_support_winning_logloss.append(nowcast_logloss)
                if economic_enabled:
                    economic_nowcast_events[catalog.station.icao] += 1
                    selected_probs = nowcast_lcb if args.economic_lcb else nowcast_probs
                    if args.economic_sweep:
                        economic_nowcast_signals.append(
                            (catalog.station.icao, selected_probs, nowcast_market_raw, outcome),
                        )
                    if args.economic:
                        trade = select_trade(
                            selected_probs,
                            nowcast_market_raw,
                            outcome,
                            min_edge=args.min_edge,
                            spread=args.spread_cents / 100.0,
                            fee_rate=args.fee_rate,
                        )
                        if trade is not None:
                            economic_nowcast.append(
                                EconomicRow(
                                    ref.date,
                                    catalog.station.icao,
                                    trade,
                                    nowcast_price_age,
                                )
                            )
                            if args.nautilus:
                                item = market_by_label.get(trade.bracket)
                                if item is not None:
                                    replayed = _replay_trade_nautilus(
                                        item,
                                        fill=trade.fill,
                                        quote_ts=nowcast_price_cutoff,
                                        quantity=args.nautilus_quantity,
                                        fee_rate=args.fee_rate,
                                        won=trade.won,
                                        description=trade.bracket,
                                    )
                                    if replayed is not None:
                                        engine_pnl, won = replayed
                                        nautilus_nowcast.append(
                                            (
                                                engine_pnl,
                                                trade.pnl * float(args.nautilus_quantity),
                                                won,
                                            ),
                                        )
                nowcast_rows.append(
                    (
                        ref.date.isoformat(),
                        catalog.station.icao,
                        ref.kind,
                        outcome,
                        nowcast_raw_sum,
                        nowcast_brier,
                        market_now_brier,
                        nowcast_logloss,
                        market_now_logloss,
                        nowcast_top1,
                        market_now_top1,
                    ),
                )

    if not rows:
        print(f"no benchmark rows skipped={skipped}")
        return 1

    print(
        "date station kind outcome raw_sum model_brier market_brier "
        "model_logloss market_logloss model_top1 market_top1",
    )
    for row in rows:
        print(" ".join(str(value) for value in row))

    count = len(rows)
    means = {
        "model_brier": sum(float(row[5]) for row in rows) / count,
        "market_brier": sum(float(row[6]) for row in rows) / count,
        "model_logloss": sum(float(row[7]) for row in rows) / count,
        "market_logloss": sum(float(row[8]) for row in rows) / count,
        "model_top1": sum(bool(row[9]) for row in rows) / count,
        "market_top1": sum(bool(row[10]) for row in rows) / count,
        "raw_sum": sum(float(row[4]) for row in rows) / count,
    }
    print(
        f"n={count} skipped={skipped} "
        f"station_mismatch_skips={station_mismatch_skips} "
        f"stale_price_skips={stale_price_skips} "
        f"model_brier={means['model_brier']:.4f} "
        f"market_brier={means['market_brier']:.4f} "
        f"model_logloss={means['model_logloss']:.4f} "
        f"market_logloss={means['market_logloss']:.4f} "
        f"model_top1={means['model_top1']:.4f} market_top1={means['market_top1']:.4f} "
        f"raw_sum={means['raw_sum']:.4f}",
    )
    g2_baseline_report = _print_proper_metrics(
        "baseline",
        baseline_rps,
        baseline_calibration_pairs,
        baseline_market_rps,
        baseline_market_calibration_pairs,
    )

    if args.by_station:
        print("\nBY STATION (baseline)")
        _group_metrics(
            rows,
            label="model",
            model_brier_index=5,
            market_brier_index=6,
            model_logloss_index=7,
            market_logloss_index=8,
            model_top1_index=9,
            market_top1_index=10,
        )

    if args.economic:
        economic_baseline_report = _print_economic(
            "baseline",
            economic_baseline,
            economic_baseline_events,
            events=count,
            min_edge=args.min_edge,
            spread=args.spread_cents / 100.0,
            fee_rate=args.fee_rate,
            by_station=args.by_station,
            bootstrap_seed=args.bootstrap_seed,
        )
        if args.economic_walk_forward:
            walk_forward_baseline_report = _print_walk_forward_economic(
                "baseline",
                economic_baseline,
                bankroll=args.walk_forward_bankroll,
                daily_fraction=args.walk_forward_fraction,
                max_daily_loss_fraction=args.walk_forward_max_daily_loss,
                max_drawdown_fraction=args.walk_forward_max_drawdown,
            )
        if args.economic_stress:
            stress_baseline_report = _print_walk_forward_stress(
                "baseline",
                economic_baseline,
                bankroll=args.walk_forward_bankroll,
                daily_fraction=args.walk_forward_fraction,
                max_daily_loss_fraction=args.walk_forward_max_daily_loss,
                max_drawdown_fraction=args.walk_forward_max_drawdown,
            )
            stale_baseline_report = _print_walk_forward_stale(
                "baseline",
                economic_baseline,
                max_price_age_min=args.max_price_age_min,
                bankroll=args.walk_forward_bankroll,
                daily_fraction=args.walk_forward_fraction,
                max_daily_loss_fraction=args.walk_forward_max_daily_loss,
                max_drawdown_fraction=args.walk_forward_max_drawdown,
            )
    if args.economic_sweep:
        _print_economic_sweep(
            "baseline",
            economic_baseline_signals,
            spreads=sweep_spreads,
            fee_rates=sweep_fee_rates,
            min_edges=sweep_min_edges,
        )

    report: dict[str, object] = {
        "schema_version": 1,
        "kind": "polyweather.g3",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "window": {
            "start": args.start.isoformat(),
            "end": args.end.isoformat(),
            "cutoff_hour": args.cutoff_hour,
            "nowcast_cutoff": args.nowcast_cutoff,
            "cities": args.cities,
            "kinds": args.kinds,
            "model": args.model,
            "lead_days": args.lead_days,
            "price_lag_sec": args.price_lag_sec,
        },
        "config": {
            "economic": args.economic,
            "economic_walk_forward": args.economic_walk_forward,
            "economic_stress": args.economic_stress,
            "economic_lcb": args.economic_lcb,
            "min_edge": args.min_edge,
            "spread": args.spread_cents / 100.0,
            "fee_rate": args.fee_rate,
            "bootstrap_seed": args.bootstrap_seed,
            "max_price_age_min": args.max_price_age_min,
            "bankroll": args.walk_forward_bankroll,
            "daily_fraction": args.walk_forward_fraction,
            "max_daily_loss_fraction": args.walk_forward_max_daily_loss,
            "max_drawdown_fraction": args.walk_forward_max_drawdown,
            "distribution": args.distribution,
            "student_t_df": args.student_t_df,
            "student_t_halflife_days": args.student_t_halflife_days,
            "student_t_min_samples": args.student_t_min_samples,
            "min_samples": args.min_samples,
            "smoothing": args.smoothing,
            "ladder_floor": args.ladder_floor,
            "label_pit": args.label_pit,
            "nowcast_late_high_hour": args.nowcast_late_high_hour,
            "by_station": args.by_station,
            "fill_model": "assumed_full_at_last_trade_plus_spread",
            "fee_model": "fee_rate*p*(1-p)",
        },
        "caveats": [
            "Economic fills assume full execution at last trade plus spread; "
            "no historical L2 depth, latency, or market impact.",
            "Stress scenarios perturb selected trades; they are not independent venue simulations.",
            "Baseline invert_outcomes is an arithmetic all-wins upper bound "
            "when every baseline trade loses; do not treat it as a plausible return.",
            "Sharpe is null when fewer than 30 daily returns are available.",
        ],
        "skips": {
            "station_mismatch": station_mismatch_skips,
            "stale_price": stale_price_skips,
        },
        "baseline": {
            "n": count,
            "skipped": skipped,
            "metrics": means,
            "g2": g2_baseline_report,
            "economic": economic_baseline_report,
            "walk_forward": walk_forward_baseline_report,
            "stress": stress_baseline_report,
            "stale_quote": stale_baseline_report,
        },
        "nowcast": None,
    }

    if args.nowcast_cutoff is not None:
        print(f"\nNOWCAST cutoff={args.nowcast_cutoff}")
        if not nowcast_rows:
            print(f"no nowcast rows skipped={skipped_nowcast}")
            if args.report_json:
                _write_report(args.report_json, report)
            if args.calibration_artifact_out is not None:
                print("calibration artifact requested but no nowcast rows")
                return 1
            return 0
        print(
            "date station kind outcome raw_sum nowcast_brier market_brier "
            "nowcast_logloss market_logloss nowcast_top1 market_top1",
        )
        for row in nowcast_rows:
            print(" ".join(str(value) for value in row))
        nowcast_count = len(nowcast_rows)
        nowcast_means = {
            "nowcast_brier": sum(float(row[5]) for row in nowcast_rows) / nowcast_count,
            "market_brier": sum(float(row[6]) for row in nowcast_rows) / nowcast_count,
            "nowcast_logloss": sum(float(row[7]) for row in nowcast_rows) / nowcast_count,
            "market_logloss": sum(float(row[8]) for row in nowcast_rows) / nowcast_count,
            "nowcast_top1": sum(bool(row[9]) for row in nowcast_rows) / nowcast_count,
            "market_top1": sum(bool(row[10]) for row in nowcast_rows) / nowcast_count,
            "raw_sum": sum(float(row[4]) for row in nowcast_rows) / nowcast_count,
        }
        print(
            f"n={nowcast_count} skipped={skipped_nowcast} "
            f"station_mismatch_skips={station_mismatch_skips} "
            f"stale_price_skips={stale_price_skips} "
            f"nowcast_brier={nowcast_means['nowcast_brier']:.4f} "
            f"market_brier={nowcast_means['market_brier']:.4f} "
            f"nowcast_logloss={nowcast_means['nowcast_logloss']:.4f} "
            f"market_logloss={nowcast_means['market_logloss']:.4f} "
            f"nowcast_top1={nowcast_means['nowcast_top1']:.4f} "
            f"market_top1={nowcast_means['market_top1']:.4f} "
            f"raw_sum={nowcast_means['raw_sum']:.4f}",
        )
        g2_nowcast_report = _print_proper_metrics(
            "nowcast",
            nowcast_rps,
            nowcast_calibration_pairs,
            nowcast_market_rps,
            nowcast_market_calibration_pairs,
        )
        g2_nowcast_support = _support_report(
            zero_support_winning_logloss,
            supported_winning_logloss,
        )
        _print_support("nowcast", g2_nowcast_support)
        if args.nowcast_temperature and nowcast_signals:
            _print_temperature(
                nowcast_signals,
                min_history=args.temperature_min_history,
            )
        if args.nowcast_calibration_walk_forward and nowcast_signals:
            nowcast_calibration_wf_report = _print_calibration_walk_forward(
                nowcast_signals,
                min_pairs=args.calibration_min_pairs,
                method=args.calibration_method,
                shrinkages=args.calibration_shrinkage,
                blend_weights=calibration_blend_weights,
                select=args.calibration_shrinkage_select,
                select_min_events=args.calibration_shrinkage_min_events,
                select_objective=args.calibration_shrinkage_objective,
            )
        if args.nowcast_group and nowcast_signals:
            _print_nowcast_group(args.nowcast_group, nowcast_signals)
        if blend_weights and nowcast_signals:
            _print_blend_metrics("in_sample_pooled", nowcast_signals, blend_weights)
            blend_dates = sorted({signal[0] for signal in nowcast_signals})
            split_date = blend_dates[len(blend_dates) // 2]
            early = [signal for signal in nowcast_signals if signal[0] < split_date]
            late = [signal for signal in nowcast_signals if signal[0] >= split_date]
            if early:
                _print_blend_metrics(
                    f"in_sample_early<{split_date}",
                    early,
                    blend_weights,
                )
            if late:
                _print_blend_metrics(
                    f"in_sample_late>={split_date}",
                    late,
                    blend_weights,
                )
            _print_walk_forward_blend(
                nowcast_signals,
                blend_weights,
                min_history=args.blend_min_history,
                objective=args.blend_objective,
                group_by=args.blend_group,
            )
        if args.by_station:
            print("\nBY STATION (nowcast)")
            _group_metrics(
                nowcast_rows,
                label="nowcast",
                model_brier_index=5,
                market_brier_index=6,
                model_logloss_index=7,
                market_logloss_index=8,
                model_top1_index=9,
                market_top1_index=10,
            )
        if args.economic:
            economic_nowcast_report = _print_economic(
                "nowcast",
                economic_nowcast,
                economic_nowcast_events,
                events=nowcast_count,
                min_edge=args.min_edge,
                spread=args.spread_cents / 100.0,
                fee_rate=args.fee_rate,
                by_station=args.by_station,
                bootstrap_seed=args.bootstrap_seed,
            )
            if args.economic_walk_forward:
                walk_forward_nowcast_report = _print_walk_forward_economic(
                    "nowcast",
                    economic_nowcast,
                    bankroll=args.walk_forward_bankroll,
                    daily_fraction=args.walk_forward_fraction,
                    max_daily_loss_fraction=args.walk_forward_max_daily_loss,
                    max_drawdown_fraction=args.walk_forward_max_drawdown,
                )
            if args.economic_stress:
                stress_nowcast_report = _print_walk_forward_stress(
                    "nowcast",
                    economic_nowcast,
                    bankroll=args.walk_forward_bankroll,
                    daily_fraction=args.walk_forward_fraction,
                    max_daily_loss_fraction=args.walk_forward_max_daily_loss,
                    max_drawdown_fraction=args.walk_forward_max_drawdown,
                )
                stale_nowcast_report = _print_walk_forward_stale(
                    "nowcast",
                    economic_nowcast,
                    max_price_age_min=args.max_price_age_min,
                    bankroll=args.walk_forward_bankroll,
                    daily_fraction=args.walk_forward_fraction,
                    max_daily_loss_fraction=args.walk_forward_max_daily_loss,
                    max_drawdown_fraction=args.walk_forward_max_drawdown,
                )
        if args.economic_sweep:
            _print_economic_sweep(
                "nowcast",
                economic_nowcast_signals,
                spreads=sweep_spreads,
                fee_rates=sweep_fee_rates,
                min_edges=sweep_min_edges,
            )
        report["nowcast"] = {
            "n": nowcast_count,
            "skipped": skipped_nowcast,
            "metrics": nowcast_means,
            "g2": g2_nowcast_report,
            "support": g2_nowcast_support,
            "calibration_walk_forward": nowcast_calibration_wf_report,
            "economic": economic_nowcast_report,
            "walk_forward": walk_forward_nowcast_report,
            "stress": stress_nowcast_report,
            "stale_quote": stale_nowcast_report,
        }
    if args.nautilus:
        nautilus_report: dict[str, object] = {}
        for label, rows_nt in (
            ("baseline", nautilus_baseline),
            ("nowcast", nautilus_nowcast),
        ):
            if not rows_nt:
                continue
            engine_total = sum(row[0] for row in rows_nt)
            paper_total = sum(row[1] for row in rows_nt)
            max_diff = max(abs(row[0] - row[1]) for row in rows_nt)
            wins = sum(row[2] for row in rows_nt)
            nautilus_report[label] = {
                "trades": len(rows_nt),
                "wins": wins,
                "account_pnl": engine_total,
                "paper_pnl": paper_total,
                "max_abs_diff": max_diff,
            }
            print(
                f"\nNAUTILUS {label} trades={len(rows_nt)} wins={wins} "
                f"account_pnl={engine_total:.4f} "
                f"paper_pnl={paper_total:.4f} "
                f"max_abs_diff={max_diff:.12f} "
                f"quantity={args.nautilus_quantity}",
            )
        report["nautilus"] = {
            "quantity": float(args.nautilus_quantity),
            "by_policy": nautilus_report,
        }
    if args.calibration_artifact_out is not None:
        assert args.calibration_model_version is not None
        if not nowcast_calibration_pairs or nowcast_calibration_cutoff is None:
            print("calibration artifact requested but no nowcast calibration pairs")
            return 1
        if len(nowcast_calibration_pairs) < args.calibration_min_pairs:
            print(
                "calibration artifact requested but only "
                f"{len(nowcast_calibration_pairs)} pairs "
                f"< {args.calibration_min_pairs}",
            )
            return 1
        if nowcast_calibration_cutoff >= FORWARD_TEST_START:
            print(
                f"refusing calibration artifact at {nowcast_calibration_cutoff}: "
                "forward holdout outcomes are reserved",
            )
            return 1
        if args.calibration_method == "beta":
            calibrator = BetaCalibrator.fit(nowcast_calibration_pairs)
        else:
            calibrator = IsotonicCalibrator.fit(nowcast_calibration_pairs)
        if calibrator is None:
            print("calibration fit returned no calibrator")
            return 1
        version = args.calibration_model_version.strip()
        path = args.calibration_artifact_out.resolve()
        config = {
            "artifact_schema": CALIBRATION_ARTIFACT_SCHEMA,
            "model_version": version,
            "model_family": CALIBRATION_MODEL_FAMILY,
            "base_model_family": NOWCAST_MODEL_FAMILY,
            "base_models": [args.model],
            "lead_days": args.lead_days,
            "method": args.calibration_method,
            "shrinkage": args.calibration_shrinkage[0],
            "bracket_source": "market_catalog",
            "ladder_source": "closed_event_catalog",
            "kinds": sorted(kinds),
            "data_cutoff": nowcast_calibration_cutoff.isoformat(),
            "n_pairs": len(nowcast_calibration_pairs),
            "n_events": nowcast_count,
            "min_pairs": args.calibration_min_pairs,
            "cutoff_hour": args.cutoff_hour,
            "nowcast_cutoff": args.nowcast_cutoff,
            "max_price_age_min": args.max_price_age_min,
            "start": args.start.isoformat(),
            "end": args.end.isoformat(),
            "source_table": "event_snapshots",
            "label_table": "settlement_labels",
        }
        with PostgresStore(args.dsn) as store:
            existing = store.model_version_sha256(version)
            if existing is not None:
                print(f"model_version={version} already registered sha256={existing}")
                return 1
            artifact_sha256 = write_calibration_artifact(
                path,
                calibrator=calibrator,
                model_version=version,
                data_cutoff=nowcast_calibration_cutoff,
                config=config,
            )
            store.record_model_version(
                ModelVersion(
                    model_version=version,
                    model_family=CALIBRATION_MODEL_FAMILY,
                    data_cutoff=nowcast_calibration_cutoff,
                    config_hash=payload_hash(config),
                    config=config,
                    artifact_path=str(path),
                    artifact_sha256=artifact_sha256,
                ),
            )
            store.commit()
        report["calibration_artifact"] = {
            "model_version": version,
            "artifact_path": str(path),
            "artifact_sha256": artifact_sha256,
            "data_cutoff": nowcast_calibration_cutoff.isoformat(),
            "n_pairs": len(nowcast_calibration_pairs),
            "method": args.calibration_method,
            "shrinkage": args.calibration_shrinkage[0],
            "bracket_source": "market_catalog",
            "kinds": sorted(kinds),
        }
        print(
            f"\nCALIBRATION model_version={version} method={args.calibration_method} "
            f"shrinkage={args.calibration_shrinkage[0]:.2f} "
            f"pairs={len(nowcast_calibration_pairs)} "
            f"cutoff={nowcast_calibration_cutoff} artifact={path} "
            f"sha256={artifact_sha256}",
        )
    if args.report_json:
        _write_report(args.report_json, report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
