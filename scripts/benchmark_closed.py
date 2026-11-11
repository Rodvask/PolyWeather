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

With ``--economic`` it buys at most one YES bracket per event at the raw
last-trade price plus ``--spread-cents``, rounded up to a one-cent tick, and
charges the documented taker fee. Closed-event history is backfilled at
15-minute fidelity, so use ``--price-lag-sec 900`` to exclude the cutoff bar.
The result is a sensitivity analysis, not an executable backtest:
`/prices-history` has no historical bid/ask depth, so the fill assumption is
unverified.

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
import os
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from polyweather.domain.catalog import CatalogMarket, EventCatalog, build_catalogs
from polyweather.domain.models import SettlementStatistic, Unit
from polyweather.domain.settlement import temperature_for_unit
from polyweather.domain.stations import StationSpec, initial_stations
from polyweather.execution.nautilus_backtest import Quote, run_entry_backtest
from polyweather.execution.replay import datetime_to_ns
from polyweather.features.nowcast import observed_so_far_f
from polyweather.models.baseline import (
    ForecastSample,
    NoResidualsError,
    brier_score,
    expected_calibration_error,
    fit_residuals,
    log_loss,
)
from polyweather.models.calibrate import calibration_slope
from polyweather.models.economics import Trade, select_trade, summarize_trades
from polyweather.models.evaluation import ranked_probability_score
from polyweather.models.nowcast import nowcast_anchor
from polyweather.storage.postgres import PostgresStore

DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)
SHORTLIST = ("los-angeles", "houston", "denver", "seattle", "miami")
MAX_MARKET_SUM = Decimal("1.20")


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
    label_as_of: datetime | None = None,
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
        fitted = fit_residuals(samples, min_samples=min_samples)
    except ValueError:
        return None
    forecast_f = _to_f(forecast[0], forecast[1])
    try:
        return fitted.bracket_probabilities(
            station_id=catalog.station.station_id,
            statistic=SettlementStatistic(ref.kind),
            model=model,
            lead_days=lead_days,
            month=ref.date.month,
            forecast_f=forecast_f,
            brackets=catalog.brackets,
            smoothing=smoothing,
        )
    except NoResidualsError:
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
) -> tuple[dict[str, float], dict[str, float]] | None:
    ref = catalog.ref
    sample = nowcast_samples.get(
        (catalog.station.station_id, ref.date, SettlementStatistic(ref.kind)),
    )
    if sample is None:
        return None
    training = [item for item in nowcast_samples.values() if item.date_local < ref.date]
    try:
        fitted = fit_residuals(training, min_samples=min_samples)
        probabilities = fitted.bracket_probabilities(
            station_id=sample.station_id,
            statistic=sample.statistic,
            model=sample.model,
            lead_days=sample.lead_days,
            month=ref.date.month,
            forecast_f=sample.forecast_f,
            brackets=catalog.brackets,
            smoothing=smoothing,
        )
        intervals = fitted.bracket_probabilities_with_lcb(
            station_id=sample.station_id,
            statistic=sample.statistic,
            model=sample.model,
            lead_days=sample.lead_days,
            month=ref.date.month,
            forecast_f=sample.forecast_f,
            brackets=catalog.brackets,
        )
        return probabilities, {label: interval[1] for label, interval in intervals.items()}
    except (NoResidualsError, ValueError):
        return None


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
    """Replay one selected bracket through Nautilus with a synthetic L1 ask."""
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


def _print_economic(
    label: str,
    rows: list[tuple[str, Trade]],
    event_counts: Counter[str],
    *,
    events: int,
    min_edge: float,
    spread: float,
    fee_rate: float,
    by_station: bool,
) -> None:
    summary = summarize_trades(trade for _, trade in rows)
    trades = int(summary["trades"])
    wins = int(summary["wins"])
    win_rate = wins / trades if trades else 0.0
    print(
        f"\nECONOMIC {label} events={events} trades={trades} wins={wins} "
        f"win_rate={win_rate:.4f} cost={summary['cost']:.4f} "
        f"pnl={summary['pnl']:.4f} roi={summary['roi'] * 100:.2f}% "
        f"min_edge={min_edge:.3f} spread={spread:.3f} fee_rate={fee_rate:.3f}",
    )
    if not by_station:
        return
    groups: dict[str, list[tuple[str, Trade]]] = {}
    for row in rows:
        groups.setdefault(row[0], []).append(row)
    for station in sorted(event_counts):
        group = groups.get(station, [])
        station_summary = summarize_trades(trade for _, trade in group)
        station_trades = int(station_summary["trades"])
        station_wins = int(station_summary["wins"])
        station_win_rate = station_wins / station_trades if station_trades else 0.0
        print(
            f"  {station} trades={station_trades}/{event_counts[station]} "
            f"wins={station_wins} win_rate={station_win_rate:.4f} "
            f"cost={station_summary['cost']:.4f} pnl={station_summary['pnl']:.4f} "
            f"roi={station_summary['roi'] * 100:.2f}%",
        )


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


def _print_proper_metrics(
    label: str,
    rps_scores: list[float],
    calibration_pairs: list[tuple[float, bool]],
    market_rps_scores: list[float],
    market_calibration_pairs: list[tuple[float, bool]],
) -> None:
    if not rps_scores:
        return
    slope = calibration_slope(calibration_pairs)
    slope_text = f"{slope:.4f}" if slope is not None else "nan"
    market_rps = (
        f"{sum(market_rps_scores) / len(market_rps_scores):.4f}"
        if market_rps_scores
        else "nan"
    )
    ece = expected_calibration_error(calibration_pairs)
    market_ece = expected_calibration_error(market_calibration_pairs)
    print(
        f"G2 {label} rps={sum(rps_scores) / len(rps_scores):.4f} "
        f"market_rps={market_rps} ece={ece:.4f} market_ece={market_ece:.4f} "
        f"calibration_slope={slope_text} calibration_pairs={len(calibration_pairs)}",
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
    parser.add_argument("--smoothing", type=float, default=1.0)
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
        help="also replay each economic trade through the Nautilus fill/settlement engine",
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
    args = parser.parse_args()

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
    if args.smoothing < 0:
        parser.error("--smoothing must be non-negative")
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
    if args.nautilus and not args.economic:
        parser.error("--nautilus requires --economic")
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
    economic_baseline: list[tuple[str, Trade]] = []
    economic_nowcast: list[tuple[str, Trade]] = []
    economic_baseline_signals: list[
        tuple[str, dict[str, float], dict[str, float], str]
    ] = []
    economic_nowcast_signals: list[
        tuple[str, dict[str, float], dict[str, float], str]
    ] = []
    baseline_rps: list[float] = []
    baseline_market_rps: list[float] = []
    baseline_calibration_pairs: list[tuple[float, bool]] = []
    baseline_market_calibration_pairs: list[tuple[float, bool]] = []
    nowcast_rps: list[float] = []
    nowcast_market_rps: list[float] = []
    nowcast_calibration_pairs: list[tuple[float, bool]] = []
    nowcast_market_calibration_pairs: list[tuple[float, bool]] = []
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
            stations = {station.station_id: station for station in initial_stations()}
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
            nowcast_anchors = {
                key: sample.forecast_f for key, sample in nowcast_samples.items()
            }
        for catalog in build_catalogs(store.latest_events(active=True)):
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
                label_as_of=cutoff if args.label_pit else None,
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
                    (probability, label == outcome)
                    for label, probability in model_probs.items()
                )
                baseline_market_calibration_pairs.extend(
                    (probability, label == outcome)
                    for label, probability in market_probs.items()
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
                        economic_baseline.append((catalog.station.icao, trade))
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
                )
                if nowcast_market is None or nowcast_ladder is None:
                    skipped_nowcast += 1
                    continue
                nowcast_probs, nowcast_lcb = nowcast_ladder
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
                    nowcast_market_calibration_pairs.extend(
                        (probability, label == outcome)
                        for label, probability in nowcast_market_probs.items()
                    )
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
                            economic_nowcast.append((catalog.station.icao, trade))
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
    _print_proper_metrics(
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
        _print_economic(
            "baseline",
            economic_baseline,
            economic_baseline_events,
            events=count,
            min_edge=args.min_edge,
            spread=args.spread_cents / 100.0,
            fee_rate=args.fee_rate,
            by_station=args.by_station,
        )
    if args.economic_sweep:
        _print_economic_sweep(
            "baseline",
            economic_baseline_signals,
            spreads=sweep_spreads,
            fee_rates=sweep_fee_rates,
            min_edges=sweep_min_edges,
        )

    if args.nowcast_cutoff is not None:
        print(f"\nNOWCAST cutoff={args.nowcast_cutoff}")
        if not nowcast_rows:
            print(f"no nowcast rows skipped={skipped_nowcast}")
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
        _print_proper_metrics(
            "nowcast",
            nowcast_rps,
            nowcast_calibration_pairs,
            nowcast_market_rps,
            nowcast_market_calibration_pairs,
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
            _print_economic(
                "nowcast",
                economic_nowcast,
                economic_nowcast_events,
                events=nowcast_count,
                min_edge=args.min_edge,
                spread=args.spread_cents / 100.0,
                fee_rate=args.fee_rate,
                by_station=args.by_station,
            )
        if args.economic_sweep:
            _print_economic_sweep(
                "nowcast",
                economic_nowcast_signals,
                spreads=sweep_spreads,
                fee_rates=sweep_fee_rates,
                min_edges=sweep_min_edges,
            )
    if args.nautilus:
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
            print(
                f"\nNAUTILUS {label} trades={len(rows_nt)} wins={wins} "
                f"account_pnl={engine_total:.4f} "
                f"paper_pnl={paper_total:.4f} "
                f"max_abs_diff={max_diff:.12f} "
                f"quantity={args.nautilus_quantity}",
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
