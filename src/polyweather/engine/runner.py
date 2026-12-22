"""One engine cycle: observe, price, decide, execute, mark, settle."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from psycopg.types.json import Jsonb

from polyweather.data.ensemble import (
    EnsembleForecast,
    ForecastError,
    OpenMeteoEnsembleClient,
)
from polyweather.data.gamma import GammaClient
from polyweather.data.metar import MetarClient
from polyweather.domain.stations import StationSpec
from polyweather.engine.config import EngineConfig
from polyweather.engine.consensus import plan_consensus_entry, side_market_probability
from polyweather.engine.decide import (
    BUY,
    NO,
    YES,
    Action,
    Book,
    Budget,
    Contract,
    Holding,
    decide_event,
)
from polyweather.engine.execution import Executor, LiveExecutor
from polyweather.engine.market import Ladder, LadderBracket, fetch_books, ladders_from_events
from polyweather.engine.model import (
    BlendedEstimate,
    BracketProbability,
    DayTrace,
    RiseEstimate,
    blended_bracket_probabilities,
    bracket_probabilities,
    build_traces,
    estimate_rise,
    forecast_rise_estimate,
)
from polyweather.engine.notify import Fill as FillNotice
from polyweather.engine.notify import Notifier, format_fill, format_settlement
from polyweather.engine.skill import (
    MAX_SPREAD,
    Skill,
    in_play,
    market_probability,
    sample_slot,
)
from polyweather.engine.store import EngineStore, PositionRow
from polyweather.storage.postgres import PostgresStore

LOG = logging.getLogger("polyweather.engine")
CATALOG_REFRESH = timedelta(minutes=10)
HISTORY_YEARS = 3
_EPS = 1e-9
# Quantiles of the final daily high published with the event state.
OUTLOOK_QUANTILES = (0.1, 0.5, 0.9)
# Resolved predictions are kept this long; the skill window is shorter.
PREDICTION_RETENTION = timedelta(days=60)
FORECAST_RETENTION = timedelta(days=30)


@dataclass(slots=True)
class EventView:
    """A ladder priced at one instant."""

    ladder: Ladder
    status: str
    local_time: str
    max_so_far: int | None = None
    latest: int | None = None
    last_obs_at: datetime | None = None
    # When the next routine report is due; until it is published the market
    # may already know it, so no entries close to or after this time.
    next_report_at: datetime | None = None
    # The latest report sits at least ``min_drop`` below the day's high, or the
    # day is over. While the temperature is still at its high the rest of the
    # day depends on weather the model does not see, and the market does.
    high_turned: bool = False
    analog_days: int = 0
    open_tail: float | None = None
    estimate: RiseEstimate | BlendedEstimate | None = None
    forecast_members: int = 0
    forecast_at: datetime | None = None
    contracts: list[Contract] = field(default_factory=list)
    probabilities: dict[str, BracketProbability] = field(default_factory=dict)

    @property
    def priced(self) -> bool:
        return self.status == "ok"


@dataclass(slots=True)
class CycleReport:
    events: int = 0
    candidates: int = 0
    orders: int = 0
    errors: list[str] = field(default_factory=list)


def _local_day_bounds(day: date, timezone: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(timezone)
    start = datetime.combine(day, time.min, tzinfo=tz)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def _sell_proceeds(
    filled_shares: float,
    avg_price: float,
    fee: float,
    held_shares: float,
) -> tuple[float, float]:
    """Clamp a sell to locally held shares and allocate its fee pro rata."""
    sold = min(filled_shares, held_shares)
    fee_used = fee * sold / filled_shares if filled_shares > _EPS else 0.0
    return sold, sold * avg_price - fee_used


class Engine:
    def __init__(
        self,
        config: EngineConfig,
        pg: PostgresStore,
        executor: Executor,
        *,
        http: httpx.AsyncClient,
        gamma: GammaClient,
        metar: MetarClient,
        forecast: OpenMeteoEnsembleClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        notifier: Notifier | None = None,
    ) -> None:
        self.config = config
        self.pg = pg
        self.store = EngineStore(pg.conn)
        self.executor = executor
        self.http = http
        self.gamma = gamma
        self.metar = metar
        self.forecast = forecast
        self.clock = clock
        self.notifier = notifier
        self._loss_limit_notified: date | None = None
        self._brake_notified: date | None = None
        self.bankroll = self.store.ensure_account(config.mode, config.bankroll)
        self.store.drop_unfinished_cycles(config.mode)
        pg.commit()
        self._ladders: list[Ladder] = []
        self._catalog_at: datetime | None = None
        self._history: dict[tuple[str, str, date], dict[date, DayTrace]] = {}
        self._forecasts: dict[tuple[str, date, str], EnsembleForecast] = {}
        self._metar_primed = False

    # ------------------------------------------------------------------ data
    async def _refresh_catalog(self, now: datetime, held_slugs: set[str]) -> None:
        if self._catalog_at is not None and now - self._catalog_at < CATALOG_REFRESH:
            missing = held_slugs - {ladder.slug for ladder in self._ladders}
            if not missing:
                return
        events = list(await self.gamma.fetch_weather_events(limit=100, max_pages=30))
        known = {event.slug for event in events}
        for slug in sorted(held_slugs - known):
            event = await self.gamma.fetch_event_by_slug(slug)
            if event is not None:
                events.append(event)
        # Listings drop an event once all of its markets close, before its
        # predictions learn the outcome. Fetch those by id until they resolve;
        # otherwise the skill gate only ever scores the brackets that closed
        # while the rest of the day was still trading.
        listed = {event.event_id for event in events}
        since = now.date() - timedelta(days=self.config.skill_days)
        pending = [eid for eid in self.store.unresolved_events(since) if eid not in listed]
        if pending:
            events.extend(await self.gamma.fetch_events_by_ids(pending))
        self._ladders = ladders_from_events(events, stations=self.config.stations)
        self._catalog_at = now

    async def _record_metar(self, icaos: list[str]) -> None:
        if not icaos:
            return
        hours = 3 if self._metar_primed else 30
        reports = await self.metar.fetch_reports(icaos, hours=hours)
        for report in reports:
            self.pg.record_metar(report)
        self.pg.commit()
        self._metar_primed = True

    async def _refresh_forecasts(
        self, ladders: list[Ladder], now: datetime, report: CycleReport
    ) -> None:
        """Fetch point-in-time ensemble snapshots for open local days."""
        client = self.forecast
        if client is None or self.config.forecast_weight <= 0.0:
            return
        model = self.config.forecast_model
        refresh = timedelta(minutes=self.config.forecast_refresh_min)
        max_age = timedelta(minutes=self.config.forecast_max_age_min)
        oldest = now.date() - timedelta(days=2)
        self._forecasts = {
            key: value for key, value in self._forecasts.items() if key[1] >= oldest
        }
        pending: dict[tuple[str, date, str], tuple[StationSpec, date]] = {}
        for ladder in ladders:
            station = ladder.station
            local_today = now.astimezone(ZoneInfo(station.timezone)).date()
            if ladder.target_date != local_today:
                continue
            if not ladder.tradable or station.latitude is None or station.longitude is None:
                continue
            key = (station.icao, ladder.target_date, model)
            cached = self._forecasts.get(key)
            if (
                cached is not None
                and cached.fetched_at <= now
                and now - cached.fetched_at < refresh
            ):
                continue
            existing = self.store.latest_forecast(
                station.icao, ladder.target_date, model, before=now
            )
            if existing is not None and now - existing.fetched_at < refresh:
                self._forecasts[key] = existing
                continue
            pending[key] = (station, ladder.target_date)
        if not pending:
            return
        semaphore = asyncio.Semaphore(4)

        async def fetch_one(
            icao: str, target_date: date, station: StationSpec
        ) -> tuple[str, date, EnsembleForecast | None, Exception | None]:
            async with semaphore:
                try:
                    fetched = await client.fetch(
                        latitude=float(station.latitude),
                        longitude=float(station.longitude),
                        model=model,
                        forecast_days=2,
                        fetched_at=now,
                    )
                except (httpx.HTTPError, ForecastError, ValueError) as exc:
                    return icao, target_date, None, exc
                return icao, target_date, fetched, None

        results = await asyncio.gather(
            *(
                fetch_one(icao, target_date, station)
                for (icao, target_date, _model), (station, _target) in pending.items()
            )
        )
        for icao, target_date, fetched, error in results:
            key = (icao, target_date, model)
            if fetched is not None:
                self.store.upsert_forecast(icao, target_date, fetched)
                self._forecasts[key] = fetched
                continue
            assert error is not None
            report.errors.append(f"forecast {icao}: {type(error).__name__}: {error}")
            stale = self.store.latest_forecast(icao, target_date, model, before=now)
            if stale is not None and now - stale.fetched_at <= max_age:
                self._forecasts[key] = stale

    def _history_traces(self, ladder: Ladder) -> dict[date, DayTrace]:
        station = ladder.station
        key = (station.icao, ladder.unit.value, ladder.target_date)
        cached = self._history.get(key)
        if cached is not None:
            return cached
        window = timedelta(days=self.config.window_days + 1)
        traces: dict[date, DayTrace] = {}
        for years_back in range(1, HISTORY_YEARS + 1):
            try:
                centre = ladder.target_date.replace(year=ladder.target_date.year - years_back)
            except ValueError:  # 29 February
                centre = ladder.target_date.replace(
                    year=ladder.target_date.year - years_back, day=28
                )
            start, _ = _local_day_bounds(centre - window, station.timezone)
            _, end = _local_day_bounds(centre + window, station.timezone)
            rows = self.store.observations(station.icao, start, end)
            traces.update(build_traces(rows, station.timezone, ladder.unit))
        # Days just before the target are analogs too (same season, this year).
        start, _ = _local_day_bounds(ladder.target_date - window, station.timezone)
        end, _ = _local_day_bounds(ladder.target_date, station.timezone)
        traces.update(
            build_traces(self.store.observations(station.icao, start, end), station.timezone,
                         ladder.unit)
        )
        self._history[key] = traces
        return traces

    # --------------------------------------------------------------- pricing
    def price(self, ladder: Ladder, now: datetime) -> EventView:
        station = ladder.station
        local_now = now.astimezone(ZoneInfo(station.timezone))
        view = EventView(ladder=ladder, status="ok", local_time=local_now.strftime("%H:%M"))
        if not ladder.tradable:
            view.status = "closed"
            return view
        today = local_now.date()
        if ladder.target_date > today:
            view.status = "not_started"
            return view
        finished = ladder.target_date < today
        if ladder.target_date < today - timedelta(days=1):
            view.status = "closed"
            return view
        start, end = _local_day_bounds(ladder.target_date, station.timezone)
        rows = self.store.observations(station.icao, start, min(end, now))
        trace = build_traces(rows, station.timezone, ladder.unit).get(ladder.target_date)
        if trace is None or trace.last_obs_at is None:
            view.status = "no_obs"
            return view
        view.max_so_far = max(trace.values)
        view.latest = trace.values[-1]
        view.last_obs_at = trace.last_obs_at
        if finished:
            minute = 24 * 60
            if not trace.complete:
                view.status = "stale_obs"
                return view
            view.high_turned = True
        else:
            minute = local_now.hour * 60 + local_now.minute
            age = (now - view.last_obs_at).total_seconds() / 60.0
            if age > self.config.max_obs_age_min:
                view.status = "stale_obs"
                return view
            view.next_report_at = view.last_obs_at + timedelta(minutes=trace.cadence())
            view.high_turned = view.max_so_far - view.latest >= self.config.min_drop
        analog_estimate = estimate_rise(
            self._history_traces(ladder),
            target=ladder.target_date,
            minute=minute,
            max_so_far=view.max_so_far,
            latest=view.latest,
            unit=ladder.unit,
            window_days=self.config.window_days,
            min_analogs=self.config.min_analogs,
        )
        if analog_estimate is None:
            view.status = "few_analogs"
            return view
        forecast = (
            self._forecasts.get(
                (station.icao, ladder.target_date, self.config.forecast_model)
            )
            if not finished and self.config.forecast_weight > 0.0
            else None
        )
        forecast_estimate: RiseEstimate | None = None
        if forecast is not None:
            age = now - forecast.fetched_at
            if (
                timedelta(0) <= age
                <= timedelta(minutes=self.config.forecast_max_age_min)
            ):
                forecast_estimate = forecast_rise_estimate(
                    forecast,
                    target=ladder.target_date,
                    timezone=station.timezone,
                    at=view.last_obs_at,
                    max_so_far=view.max_so_far,
                    latest=view.latest,
                    unit=ladder.unit,
                )
        estimate: RiseEstimate | BlendedEstimate = analog_estimate
        if forecast is not None and forecast_estimate is not None:
            estimate = BlendedEstimate(
                analog_estimate, forecast_estimate, self.config.forecast_weight
            )
            view.forecast_members = forecast_estimate.n
            view.forecast_at = forecast.fetched_at
        view.analog_days = analog_estimate.n
        view.open_tail = estimate.open_tail(ladder.unit)
        view.estimate = estimate
        if isinstance(estimate, BlendedEstimate):
            probabilities = blended_bracket_probabilities(
                estimate.analog,
                estimate.forecast,
                view.max_so_far,
                (item.bracket for item in ladder.brackets),
                forecast_weight=estimate.forecast_weight,
            )
        else:
            probabilities = bracket_probabilities(
                estimate, view.max_so_far, (item.bracket for item in ladder.brackets)
            )
        for item, prob in zip(ladder.brackets, probabilities, strict=True):
            view.probabilities[item.market_id] = prob
            if item.closed or not item.accepting_orders:
                continue
            view.contracts.append(
                Contract(item.market_id, item.label, YES, item.yes_token, prob.p, prob.p_lcb)
            )
            view.contracts.append(
                Contract(item.market_id, item.label, NO, item.no_token, 1.0 - prob.p,
                         1.0 - prob.p_ucb)
            )
        return view

    # ----------------------------------------------------------------- cycle
    async def run_cycle(self) -> CycleReport:
        now = self.clock()
        report = CycleReport()
        mode = self.config.mode
        cycle_id = self.store.insert_cycle(mode, now)
        self.pg.commit()
        positions = {row.token_id: row for row in self.store.positions(mode)}
        oldest = now.date() - timedelta(days=2)
        self._history = {k: v for k, v in self._history.items() if k[2] >= oldest}
        try:
            await self._refresh_catalog(now, {row.event_slug for row in positions.values()})
        except (httpx.HTTPError, ValueError) as exc:
            report.errors.append(f"catalog: {type(exc).__name__}: {exc}")
        ladders = self._ladders
        relevant = [ladder for ladder in ladders if self._is_relevant(ladder, now, positions)]
        try:
            await self._record_metar(sorted({ladder.station.icao for ladder in relevant}))
        except (httpx.HTTPError, ValueError) as exc:
            report.errors.append(f"metar: {type(exc).__name__}: {exc}")
            self.pg.conn.rollback()

        # Every known ladder resolves predictions, including closed ones.
        self._settle(ladders, positions, now, report)
        skill = self.store.skill(now - timedelta(days=self.config.skill_days),
                                 self.config.skill_min_n)
        await self._refresh_forecasts(relevant, now, report)
        views = [self.price(ladder, now) for ladder in relevant]
        report.events = len(views)
        tokens = {c.token_id for view in views if view.priced for c in view.contracts}
        tokens |= set(positions)
        books: dict[str, Book] = {}
        try:
            books = await fetch_books(self.http, sorted(tokens))
        except (httpx.HTTPError, ValueError) as exc:
            report.errors.append(f"books: {type(exc).__name__}: {exc}")

        live_cash: float | None = None
        wallet_shares: dict[str, float] | None = None
        if isinstance(self.executor, LiveExecutor):
            try:
                live_cash = self.executor.cash_balance()
                wallet_shares = {p.token_id: p.shares for p in self.executor.wallet_positions()}
            except Exception as exc:  # SDK errors are not one hierarchy across transports
                report.errors.append(f"wallet: {type(exc).__name__}: {exc}")

        halted = self.config.halted
        if not halted and (live_cash is not None or not isinstance(self.executor, LiveExecutor)):
            self._trade(views, books, positions, now, report, cycle_id, live_cash, wallet_shares,
                        skill)
        self._mark(positions, books, now)
        for view in views:
            self._write_state(view, books, now)
        self._record_predictions(views, books, now)
        self.store.prune_event_state(now.date() - timedelta(days=3))
        self.store.prune_predictions(now - PREDICTION_RETENTION)
        self.store.prune_forecasts(now - FORECAST_RETENTION)

        cash, exposure, mark_value = self._account(positions, live_cash)
        self.store.finish_cycle(
            cycle_id,
            finished_at=self.clock(),
            events=report.events,
            candidates=report.candidates,
            orders=report.orders,
            halted=halted,
            cash=cash,
            exposure=exposure,
            mark_value=mark_value,
            errors=report.errors,
            config=self.config.public(),
            skill=skill.public(),
        )
        self.pg.commit()
        return report

    def _is_relevant(
        self, ladder: Ladder, now: datetime, positions: dict[str, PositionRow]
    ) -> bool:
        if any(row.event_id == ladder.event_id for row in positions.values()):
            return True
        today = now.astimezone(ZoneInfo(ladder.station.timezone)).date()
        return ladder.tradable and today - timedelta(days=1) <= ladder.target_date <= today

    # --------------------------------------------------------------- trading
    def _account(
        self, positions: dict[str, PositionRow], live_cash: float | None
    ) -> tuple[float, float, float]:
        open_rows = [row for row in positions.values() if row.status == "open"]
        exposure = sum(row.cost for row in open_rows)
        mark_value = sum(row.shares * (row.mark_bid or 0.0) for row in open_rows)
        if live_cash is not None:
            return live_cash, exposure, mark_value
        realized = self.store.realized_pnl(self.config.mode)
        return self.bankroll + realized - exposure, exposure, mark_value

    def _trade(
        self,
        views: list[EventView],
        books: dict[str, Book],
        positions: dict[str, PositionRow],
        now: datetime,
        report: CycleReport,
        cycle_id: int,
        live_cash: float | None,
        wallet_shares: dict[str, float] | None,
        skill: Skill,
    ) -> None:
        mode = self.config.mode
        cash, exposure, mark_value = self._account(positions, live_cash)
        equity = cash + mark_value
        if live_cash is not None:
            equity = min(equity, self.bankroll + self.store.realized_pnl(mode))
        day_open = self.store.equity_at(mode, now.replace(hour=0, minute=0, second=0,
                                                          microsecond=0))
        allow_entries = day_open is None or equity >= day_open * (1 - self.config.daily_loss_limit)
        # Every entry bets the model against the market price: only while the
        # model has proven the better forecaster where the engine trades.
        skilled = skill.allows_entries
        if not allow_entries:
            report.errors.append("daily loss limit reached: entries paused")
            if self._loss_limit_notified != now.date():
                self._loss_limit_notified = now.date()
                self._notify(
                    f"[{mode.upper()}] Daily loss limit reached: equity {equity:.2f} vs "
                    f"{day_open:.2f} at UTC midnight. New entries paused until tomorrow."
                )
        braked = None
        if self.config.strategy == "consensus":
            braked = self.config.consensus_brake.reason(
                self.store.consensus_results(
                    mode,
                    since=self.config.consensus_reset_at,
                ),
                self.bankroll,
            )
        if braked is not None:
            report.errors.append(f"consensus brake: {braked}: entries paused")
            if self._brake_notified != now.date():
                self._brake_notified = now.date()
                self._notify(
                    f"[{mode.upper()}] Consensus brake: {braked}. New entries paused until "
                    "ENGINE_CONSENSUS_RESET_AT is moved past the review."
                )
        blocked = self.store.recent_sells(
            mode, now - timedelta(minutes=self.config.rebuy_cooldown_min)
        )
        last_buys = self.store.last_buys(mode)
        consensus_entered = (
            self.store.consensus_bought_events(mode)
            if self.config.strategy == "consensus"
            else frozenset()
        )
        for view in views:
            if not view.priced:
                continue
            report.candidates += sum(
                1 for c in view.contracts if c.p >= self.config.policy.min_prob
            )
            holdings = {}
            for row in positions.values():
                if row.status != "open" or row.event_id != view.ladder.event_id:
                    continue
                shares = row.shares
                if wallet_shares is not None:
                    shares = min(shares, wallet_shares.get(row.token_id, 0.0))
                holdings[row.token_id] = Holding(
                    row.token_id, row.side, row.market_id, shares, row.cost
                )
            event_exposure = sum(
                row.cost
                for row in positions.values()
                if row.status == "open" and row.event_id == view.ladder.event_id
            )
            # Add to an event only after a new observation: buying again on
            # the same information only concentrates risk at a worse price.
            last_buy = last_buys.get(view.ladder.event_id)
            fresh = last_buy is None or (
                view.last_obs_at is not None and view.last_obs_at > last_buy
            )
            # The next routine report is observed (and seen by faster feeds)
            # minutes before it reaches us: entering then buys against news
            # the market already has.
            awaiting_report = view.next_report_at is not None and now >= (
                view.next_report_at - timedelta(minutes=self.config.report_guard_min)
            )
            consensus = self.config.strategy == "consensus"
            budget = Budget(
                equity=equity,
                cash=cash,
                total_exposure=exposure,
                event_exposure=event_exposure,
                # Edge entries only once the day is anchored by what was
                # observed and the high has turned, and only while the model
                # beats the market. Consensus follows the market, so neither
                # applies to it. Exits are always allowed.
                allow_entries=allow_entries
                and braked is None
                and fresh
                and not awaiting_report
                and (consensus or (skilled and self._tradable(view))),
            )
            actions = decide_event(
                view.contracts, books, holdings, self.config.policy,
                replace(budget, allow_entries=budget.allow_entries and not consensus),
                blocked_tokens=blocked,
            )
            if consensus and not actions and view.ladder.event_id not in consensus_entered:
                entry = plan_consensus_entry(
                    (
                        (contract, self._market_p(view, contract, books))
                        for contract in view.contracts
                        if contract.token_id not in blocked
                    ),
                    books,
                    self.config.policy,
                    budget,
                    self.config.consensus,
                )
                if entry is not None:
                    actions = [entry]
            if any(action.action == BUY for action in actions):
                last_buys[view.ladder.event_id] = now
            for action in actions:
                delta = self._execute(view, action, positions, now, cycle_id)
                report.orders += 1
                cash += delta
                exposure = sum(r.cost for r in positions.values() if r.status == "open")

    def _market_p(self, view: EventView, contract: Contract, books: dict[str, Book]):
        item = self._bracket(view.ladder, contract.market_id)
        return side_market_probability(contract, books, item.yes_token, item.no_token)

    def _tradable(self, view: EventView) -> bool:
        """The day is anchored and its high has turned: the states the engine enters."""
        return (
            view.high_turned
            and view.open_tail is not None
            and view.open_tail <= self.config.max_open_tail
        )

    def _record_predictions(
        self, views: list[EventView], books: dict[str, Book], now: datetime
    ) -> None:
        """Model and market probability of every in-play bracket of an open day."""
        slot = sample_slot(now)
        rows = []
        for view in views:
            if not view.priced or view.next_report_at is None:
                continue
            tradable = self._tradable(view)
            estimate = view.estimate
            if isinstance(estimate, BlendedEstimate):
                analog, forecast = estimate.analog, estimate.forecast
            else:
                analog, forecast = estimate, None
            for item in view.ladder.brackets:
                probability = view.probabilities.get(item.market_id)
                yes, no = books.get(item.yes_token), books.get(item.no_token)
                if probability is None or (yes is None and no is None):
                    continue
                market_p = market_probability(
                    yes.best_bid if yes else None,
                    yes.best_ask if yes else None,
                    no.best_bid if no else None,
                    no.best_ask if no else None,
                    max_spread=MAX_SPREAD,
                )
                if market_p is None or not in_play(market_p):
                    continue
                rows.append(
                    {
                        "market_id": item.market_id,
                        "slot": slot,
                        "event_id": view.ladder.event_id,
                        "target_date": view.ladder.target_date,
                        "p": probability.p,
                        "p_lcb": probability.p_lcb,
                        "p_ucb": probability.p_ucb,
                        "analog_p": analog.probability(view.max_so_far, item.bracket)[0],
                        "forecast_p": (
                            forecast.probability(view.max_so_far, item.bracket)[0]
                            if forecast is not None
                            else None
                        ),
                        "market_p": market_p,
                        "tradable": tradable,
                        "yes_ask": yes.best_ask if yes else None,
                        "no_ask": no.best_ask if no else None,
                    }
                )
        self.store.record_predictions(rows)

    def _bracket(self, ladder: Ladder, market_id: str) -> LadderBracket:
        return next(item for item in ladder.brackets if item.market_id == market_id)

    def _execute(
        self,
        view: EventView,
        action: Action,
        positions: dict[str, PositionRow],
        now: datetime,
        cycle_id: int,
    ) -> float:
        """Send one order, book the fill, and return the cash change."""
        ladder = view.ladder
        contract = action.contract
        result = self.executor.execute(action, ladder.fee_rate)
        self.store.insert_order(
            {
                "cycle_id": cycle_id,
                "mode": self.config.mode,
                "created_at": now,
                "event_id": ladder.event_id,
                "event_slug": ladder.slug,
                "station_id": ladder.station.station_id,
                "city": ladder.station.city,
                "target_date": ladder.target_date,
                "market_id": contract.market_id,
                "bracket_label": contract.label,
                "token_id": contract.token_id,
                "side": contract.side,
                "action": action.action,
                "reason": action.reason,
                "prob": contract.p,
                "prob_lcb": contract.p_lcb,
                "limit_price": action.limit_price,
                "requested_shares": action.shares,
                "filled_shares": result.filled_shares,
                "avg_price": result.avg_price,
                "fee": result.fee,
                "status": result.status,
                "exchange_order_id": result.exchange_order_id,
                "detail": result.detail,
            }
        )
        if result.filled_shares <= _EPS or result.avg_price is None:
            self.pg.commit()
            return 0.0
        item = self._bracket(ladder, contract.market_id)
        row = positions.get(contract.token_id)
        if row is None or row.status != "open":
            # A token re-bought after a close keeps its realized history.
            previous = self.store.realized_for(self.config.mode, contract.token_id)
            row = PositionRow(
                mode=self.config.mode,
                token_id=contract.token_id,
                event_id=ladder.event_id,
                event_slug=ladder.slug,
                station_id=ladder.station.station_id,
                city=ladder.station.city,
                target_date=ladder.target_date,
                market_id=contract.market_id,
                condition_id=item.condition_id,
                bracket_label=contract.label,
                side=contract.side,
                shares=0.0,
                cost=0.0,
                realized_pnl=previous,
                status="open",
                opened_at=now,
                updated_at=now,
            )
        notional = result.filled_shares * result.avg_price
        if action.action == BUY:
            row = replace(
                row,
                shares=row.shares + result.filled_shares,
                cost=row.cost + notional + result.fee,
                updated_at=now,
            )
            cash_delta = -(notional + result.fee)
        else:
            assert result.avg_price is not None
            if result.filled_shares > row.shares + 0.01:
                LOG.warning(
                    "clamping SELL fill: filled %.4f shares but position holds %.4f",
                    result.filled_shares,
                    row.shares,
                )
            sold, proceeds = _sell_proceeds(
                result.filled_shares, result.avg_price, result.fee, row.shares
            )
            basis = row.cost * sold / row.shares if row.shares > _EPS else 0.0
            remaining = row.shares - sold
            closed = remaining < 0.01
            row = replace(
                row,
                shares=0.0 if closed else remaining,
                cost=0.0 if closed else row.cost - basis,
                realized_pnl=row.realized_pnl + proceeds - (row.cost if closed else basis),
                status="closed" if closed else "open",
                closed_at=now if closed else None,
                updated_at=now,
            )
            cash_delta = proceeds
        positions[contract.token_id] = row
        self.store.upsert_position(row)
        self.pg.commit()
        LOG.info(
            "%s %s %s %s %.2f @ %.3f (%s)",
            self.config.mode, action.action, ladder.slug, f"{contract.label} {contract.side}",
            result.filled_shares, result.avg_price, action.reason,
        )
        self._notify(
            format_fill(
                FillNotice(
                    mode=self.config.mode,
                    action=action.action,
                    side=contract.side,
                    city=ladder.station.city,
                    bracket=contract.label,
                    target_date=ladder.target_date.isoformat(),
                    shares=result.filled_shares,
                    price=result.avg_price,
                    prob=contract.p,
                    reason=action.reason,
                )
            )
        )
        return cash_delta

    def _notify(self, text: str) -> None:
        if self.notifier is not None:
            self.notifier.send(text)

    # --------------------------------------------------- marking and settling
    def _mark(self, positions: dict[str, PositionRow], books: dict[str, Book], now: datetime):
        for token, row in list(positions.items()):
            book = books.get(token)
            if row.status != "open" or book is None:
                continue
            row = replace(row, mark_bid=book.best_bid or 0.0, mark_at=now)
            positions[token] = row
            self.store.upsert_position(row)

    def _settle(
        self,
        ladders: list[Ladder],
        positions: dict[str, PositionRow],
        now: datetime,
        report: CycleReport,
    ) -> None:
        resolved: dict[str, LadderBracket] = {}
        for ladder in ladders:
            for item in ladder.brackets:
                if item.resolved_yes is not None:
                    resolved[item.market_id] = item
        self.store.resolve_predictions(
            {market_id: bool(item.resolved_yes) for market_id, item in resolved.items()}
        )
        for token, row in list(positions.items()):
            item = resolved.get(row.market_id)
            if row.status != "open" or item is None:
                continue
            won = item.resolved_yes if row.side == YES else not item.resolved_yes
            value = 1.0 if won else 0.0
            if isinstance(self.executor, LiveExecutor) and won and row.condition_id:
                try:
                    self.executor.redeem(row.condition_id)
                except Exception as exc:  # redemption is retried next cycle
                    report.errors.append(f"redeem {row.event_slug}: {type(exc).__name__}: {exc}")
                    continue
            settled = replace(
                row,
                realized_pnl=row.realized_pnl + row.shares * value - row.cost,
                cost=0.0,
                status="settled",
                settle_value=value,
                closed_at=now,
                updated_at=now,
            )
            positions[token] = settled
            self.store.upsert_position(settled)
            self._notify(
                format_settlement(
                    self.config.mode,
                    row.side,
                    row.city,
                    row.bracket_label,
                    row.target_date.isoformat(),
                    bool(won),
                    settled.realized_pnl - row.realized_pnl,
                )
            )
        self.pg.commit()

    def _write_state(self, view: EventView, books: dict[str, Book], now: datetime) -> None:
        ladder = view.ladder
        outlook = None
        if view.estimate is not None and view.max_so_far is not None:
            outlook = {
                f"p{round(q * 100)}": view.max_so_far + view.estimate.quantile(q)
                for q in OUTLOOK_QUANTILES
            }
        # Gamma's endDate is a nominal noon UTC of the target date; the books keep
        # trading until resolution, so the day's last observation bounds it too.
        _, day_end = _local_day_bounds(ladder.target_date, ladder.station.timezone)
        end_dates = [item.end_date for item in ladder.brackets if item.end_date is not None]
        closes_at = max(min(end_dates), day_end) if end_dates else day_end

        def best(token: str) -> tuple[float | None, float | None]:
            book = books.get(token)
            return (book.best_bid, book.best_ask) if book is not None else (None, None)

        brackets = []
        for item in ladder.brackets:
            probability = view.probabilities.get(item.market_id)
            yes_bid, yes_ask = best(item.yes_token)
            no_bid, no_ask = best(item.no_token)
            brackets.append(
                {
                    "label": item.label,
                    "market_id": item.market_id,
                    "lower": float(item.bracket.low) if item.bracket.low is not None else None,
                    "upper": float(item.bracket.high) if item.bracket.high is not None else None,
                    "p": probability.p if probability is not None else None,
                    "p_lcb": probability.p_lcb if probability is not None else None,
                    "yes_bid": yes_bid,
                    "yes_ask": yes_ask,
                    "no_bid": no_bid,
                    "no_ask": no_ask,
                    "resolved_yes": item.resolved_yes,
                }
            )
        self.store.upsert_event_state(
            {
                "event_id": ladder.event_id,
                "updated_at": now,
                "event_slug": ladder.slug,
                "station_id": ladder.station.station_id,
                "icao": ladder.station.icao,
                "city": ladder.station.city,
                "target_date": ladder.target_date,
                "unit": ladder.unit.value,
                "local_time": view.local_time,
                "max_so_far": view.max_so_far,
                "current_temp": view.latest,
                "last_obs_at": view.last_obs_at,
                "analog_days": view.analog_days,
                "forecast_members": view.forecast_members,
                "forecast_at": view.forecast_at,
                "open_tail": view.open_tail,
                "high_turned": view.high_turned if view.priced else None,
                "status": view.status,
                "brackets": brackets,
                "outlook": Jsonb(outlook) if outlook is not None else None,
                "closes_at": closes_at,
            }
        )
