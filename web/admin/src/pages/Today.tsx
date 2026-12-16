import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Bracket, EngineEvent, Summary, TodayEventExtra } from "@/api/types";
import { CardClock } from "@/components/today/Clock";
import { CitiesTable } from "@/components/today/CitiesTable";
import { CityRail } from "@/components/today/CityRail";
import { OpenTailPill } from "@/components/today/Pills";
import { StatusBanner } from "@/components/today/StatusBanner";
import {
  disagrees as bracketDisagrees,
  eventEnded,
  foldLadder,
  mapStations,
  QUIET_MARKET,
  QUIET_P,
  railTabFor,
  shortBracketLabel,
  sortTodayEvents,
  tabIncludes,
  type RailTab,
} from "@/components/today/model";
import { Opportunities } from "@/components/today/Opportunities";
import { TempPanel } from "@/components/today/TempChart";
import { WorldMap } from "@/components/today/WorldMap";
import "@/styles/today.css";
import {
  Card,
  Empty,
  ErrorPanel,
  EventStatusPill,
  LoadingPage,
  Pill,
  Pnl,
  Segmented,
  SideTag,
  Toggle,
} from "@/components/ui";
import {
  ago,
  cents,
  centsValue,
  day,
  money,
  pct,
  pnlClass,
  prob,
  shares,
  signedMoney,
  temp,
} from "@/lib/format";
import { useMode } from "@/lib/mode";

type View = "focus" | "all";

function HeroStat({
  label,
  value,
  sub,
  tone,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: string;
}) {
  return (
    <div className="hero-stat">
      <span className="hero-stat-label">{label}</span>
      <span className={`hero-stat-value ${tone ?? ""}`.trim()}>{value}</span>
      <span className="hero-stat-sub">{sub ?? "\u00a0"}</span>
    </div>
  );
}

function EquitySparkline({ curve, bankroll }: { curve: Summary["curve"]; bankroll: number | null }) {
  const values = useMemo(() => curve.flatMap((point) => (point.equity === null ? [] : [point.equity])), [curve]);
  if (!values.length) return <div className="hero-spark-empty">No cycles yet</div>;
  const reference = bankroll === null ? values : [...values, bankroll];
  let low = Math.min(...reference);
  let high = Math.max(...reference);
  if (high - low < 1e-9) {
    low -= 1;
    high += 1;
  }
  const pad = (high - low) * 0.1;
  low -= pad;
  high += pad;
  const width = 220;
  const height = 56;
  const x = (index: number) => (values.length === 1 ? width / 2 : (index / (values.length - 1)) * width);
  const y = (value: number) => height - ((value - low) / (high - low)) * height;
  const line = values.map((value, index) => `${index ? "L" : "M"}${x(index).toFixed(1)} ${y(value).toFixed(1)}`).join(" ");
  const area = values.length > 1 ? `${line} L${width} ${height} L0 ${height} Z` : "";
  const last = values.length - 1;
  return (
    <svg
      className="equity-spark"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={`Equity curve ending at ${money(values[last])}`}
    >
      <defs>
        <linearGradient id="equity-spark-fill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="currentColor" stopOpacity="0.3" />
          <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
      {bankroll !== null ? (
        <line className="spark-ref" x1="0" x2={width} y1={y(bankroll)} y2={y(bankroll)} vectorEffect="non-scaling-stroke" />
      ) : null}
      {area ? <path className="spark-area" d={area} /> : null}
      {values.length > 1 ? <path className="spark-line" d={line} vectorEffect="non-scaling-stroke" /> : null}
      <circle className="spark-dot" cx={x(last)} cy={y(values[last])} r="2.5" />
    </svg>
  );
}

function TodayHero({
  summary,
  view,
  onView,
}: {
  summary: Summary;
  view: View;
  onView: (view: View) => void;
}) {
  const { kpis } = summary;
  return (
    <section className={`today-hero${summary.mode === "live" ? " is-live" : ""}`}>
      <header className="hero-head">
        <div className="hero-title">
          <div className="hero-eyebrow">
            <span className="hero-mode-dot" aria-hidden="true" />
            {summary.mode === "live" ? "Live account" : "Paper account"}
            <i aria-hidden="true" />
            {day(summary.now.slice(0, 10))}
          </div>
          <h1>Today</h1>
        </div>
        <div className="hero-actions">
          <Segmented
            label="Today view"
            value={view}
            onChange={onView}
            options={[
              { value: "focus", label: "Focus" },
              { value: "all", label: "All cities" },
            ]}
          />
        </div>
      </header>
      <div className="hero-body">
        <div className="hero-equity">
          <div className="hero-equity-copy">
            <span className="hero-metric-label">Equity</span>
            <strong>{money(kpis.equity)}</strong>
            <span className="hero-equity-delta">
              {kpis.total_pnl === null ? (
                <span className="muted">no account recorded</span>
              ) : (
                <>
                  <Pnl value={kpis.total_pnl} />
                  <span className="dim">·</span>
                  <Pnl value={kpis.total_return} kind="pct" />
                </>
              )}
            </span>
          </div>
          <EquitySparkline curve={summary.curve} bankroll={kpis.bankroll} />
        </div>
        <div className="hero-stats">
          <HeroStat
            label="P&L today"
            value={signedMoney(kpis.pnl_today)}
            tone={pnlClass(kpis.pnl_today)}
            sub={
              <>
                UTC · realized <Pnl value={kpis.realized_today} />
              </>
            }
          />
          <HeroStat
            label="Exposure"
            value={money(kpis.exposure)}
            sub={kpis.equity ? `${pct(kpis.exposure / kpis.equity)} of equity` : undefined}
          />
          <HeroStat
            label="Open positions"
            value={kpis.open_positions}
            sub={`${kpis.orders_today} orders · ${kpis.fills_today} fills`}
          />
          <HeroStat
            label="Unrealized P&L"
            value={signedMoney(kpis.unrealized_pnl)}
            tone={pnlClass(kpis.unrealized_pnl)}
            sub={kpis.unmarked_positions ? `${kpis.unmarked_positions} unmarked (at cost)` : `mark ${money(kpis.mark_value)}`}
          />
          <HeroStat label="Cash" value={money(kpis.cash)} sub={`bankroll ${money(kpis.bankroll)}`} />
          <HeroStat
            label="Total realized"
            value={signedMoney(kpis.realized_pnl)}
            tone={pnlClass(kpis.realized_pnl)}
            sub="closed & settled"
          />
        </div>
      </div>
      <StatusBanner summary={summary} />
    </section>
  );
}

/** Bid / ask in fixed slots so the slashes line up down the column. */
function Quote({ bid, ask }: { bid: number | null; ask: number | null }) {
  return (
    <span className="quote-pair">
      <span className="bid">{centsValue(bid)}</span>
      <span className="sep">/</span>
      <span className="ask">{centsValue(ask)}</span>
    </span>
  );
}

const barWidth = (value: number | null) => `${Math.min(100, Math.max(0, (value ?? 0) * 100))}%`;

function BracketRow({ bracket, gapThreshold }: { bracket: Bracket; gapThreshold: number }) {
  const classes = [
    bracket.dead || bracket.resolved_yes === false ? "dead" : "",
    bracket.contains_max ? "hit" : "",
    bracket.positions.length ? "held" : "",
    bracket.resolved_yes === true ? "won" : "",
  ]
    .filter(Boolean)
    .join(" ");
  const resolved = bracket.resolved_yes !== null && bracket.resolved_yes !== undefined;
  const disagrees = bracketDisagrees(bracket, gapThreshold);
  return (
    <tr className={classes}>
      <td className="ladder-label" title={bracket.label}>
        {resolved ? (
          <span className={`resolved ${bracket.resolved_yes ? "yes" : "no"}`} title="Resolved outcome">
            {bracket.resolved_yes ? "YES" : "NO"}
          </span>
        ) : null}
        {shortBracketLabel(bracket.label)}
      </td>
      <td
        className={`bars-cell${disagrees ? " disagree" : ""}`}
        title={
          `Model p ${prob(bracket.p)} · lcb ${prob(bracket.p_lcb)} · market ${prob(bracket.market_p)}` +
          (disagrees ? ` · disagree by ${Math.round(Math.abs(bracket.gap ?? 0) * 100)} points` : "")
        }
      >
        <div className="pbars">
          <span className="pbar-stack" aria-hidden="true">
            <span className="pbar model">
              <i style={{ width: barWidth(bracket.p) }} />
            </span>
            <span className="pbar market">
              <i style={{ width: barWidth(bracket.market_p) }} />
            </span>
          </span>
          <span className="v model">{prob(bracket.p)}</span>
          <span className="v market">{prob(bracket.market_p)}</span>
        </div>
      </td>
      <td className="num lcb-cell">{prob(bracket.p_lcb)}</td>
      <td className="num quote">
        <Quote bid={bracket.yes_bid} ask={bracket.yes_ask} />
      </td>
      <td className="num quote">
        <Quote bid={bracket.no_bid} ask={bracket.no_ask} />
      </td>
      <td className="num position-cell">
        {bracket.positions.length ? (
          bracket.positions.map((position) => (
            <div
              key={position.side}
              title={`${position.side} ${shares(position.shares)} sh @ ${cents(position.avg_cost)} · unrealized ${signedMoney(position.unrealized_pnl)}`}
            >
              <SideTag side={position.side} /> {shares(position.shares)}
              {position.unrealized_pnl !== null ? (
                <span className={`pnl ${pnlClass(position.unrealized_pnl)}`}> {signedMoney(position.unrealized_pnl)}</span>
              ) : null}
            </div>
          ))
        ) : (
          <span className="muted">—</span>
        )}
      </td>
    </tr>
  );
}

/** One muted row standing in for a run of out-of-play brackets; click to show them. */
function FoldRow({ brackets, open, onToggle }: { brackets: Bracket[]; open: boolean; onToggle: () => void }) {
  const first = shortBracketLabel(brackets[0].label);
  const last = shortBracketLabel(brackets[brackets.length - 1].label);
  return (
    <tr className={`fold-row${open ? " open" : ""}`}>
      <td colSpan={6}>
        <button
          type="button"
          className="fold-toggle"
          aria-expanded={open}
          onClick={onToggle}
          title={`Model below ${pct(QUIET_P)} and market below ${pct(QUIET_MARKET, 0)}, no position, not the bracket holding the high`}
        >
          <span className="fold-caret" aria-hidden="true">
            ▸
          </span>
          <span>
            {open ? "Hide " : ""}
            {brackets.length} brackets below {pct(QUIET_MARKET, 0)}
          </span>
          <span className="fold-range">
            {first} – {last}
          </span>
        </button>
      </td>
    </tr>
  );
}

function LadderTable({ brackets, gapThreshold }: { brackets: Bracket[]; gapThreshold: number }) {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const segments = useMemo(() => foldLadder(brackets), [brackets]);
  const toggle = (key: string) =>
    setOpen((current) => {
      const next = new Set(current);
      if (!next.delete(key)) next.add(key);
      return next;
    });
  return (
    <div className="table-wrap ladder-wrap">
      <table className="ladder">
        <thead>
          <tr>
            <th className="col-label">Bracket</th>
            <th
              className="num col-bars"
              title={`Model probability (blue) vs market-implied YES probability (%): mid of the YES bid/ask, else 1 − mid of the NO bid/ask. Amber when they disagree by ≥ ${Math.round(gapThreshold * 100)} points.`}
            >
              <span className="bars-head">
                <span className="v model">Model</span>
                <span className="v market">Mkt</span>
              </span>
            </th>
            <th className="num col-lcb lcb-cell" title="Lower confidence bound of the model probability (%)">
              LCB
            </th>
            <th className="num col-quote" title="YES best bid / best ask, in cents">
              YES b/a
            </th>
            <th className="num col-quote" title="NO best bid / best ask, in cents">
              NO b/a
            </th>
            <th className="num col-position">Position</th>
          </tr>
        </thead>
        <tbody>
          {segments.map((segment) => {
            if (segment.kind === "row") {
              return (
                <BracketRow key={segment.bracket.market_id} bracket={segment.bracket} gapThreshold={gapThreshold} />
              );
            }
            const isOpen = open.has(segment.key);
            return (
              <Fragment key={segment.key}>
                <FoldRow brackets={segment.brackets} open={isOpen} onToggle={() => toggle(segment.key)} />
                {isOpen
                  ? segment.brackets.map((bracket) => (
                      <BracketRow key={bracket.market_id} bracket={bracket} gapThreshold={gapThreshold} />
                    ))
                  : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function FocusHeld({ event }: { event: EngineEvent }) {
  const held = event.brackets.flatMap((bracket) =>
    bracket.positions.map((position) => ({ bracket, position })),
  );
  if (!held.length) return null;
  return (
    <div className="focus-held-wrap">
      {held.map(({ bracket, position }) => {
        const sideP = bracket.p === null ? null : position.side === "YES" ? bracket.p : 1 - bracket.p;
        return (
          <div key={`${bracket.market_id}-${position.side}`} className="focus-held">
            <div className="focus-held-main">
              <span className="held-kicker">Position</span>
              <SideTag side={position.side} />
              <b className="mono">{shortBracketLabel(bracket.label)}</b>
              <span className="muted">
                {shares(position.shares)} sh @ {cents(position.avg_cost)} · bid {cents(position.mark_bid)}
              </span>
            </div>
            <div className="focus-held-right">
              <span className="muted">
                Model <b className="mono">{prob(sideP)}</b>
              </span>
              <span className={`pnl strong ${pnlClass(position.unrealized_pnl)}`}>
                {signedMoney(position.unrealized_pnl)}
              </span>
            </div>
          </div>
        );
      })}
    </div>
  );
}

function EventCard({
  event,
  threshold,
  gapThreshold,
  extra,
}: {
  event: EngineEvent;
  threshold: number;
  gapThreshold: number;
  extra: TodayEventExtra | undefined;
}) {
  const obsTone = event.obs_age_s === null ? "critical" : event.obs_age_s > 3 * 3600 ? "warning" : "neutral";
  return (
    <article
      id={`event-${event.event_id}`}
      className={`ladder-card focus-card status-${event.status} ${event.positions ? "has-position" : ""}`}
    >
      <header className="event-head">
        <div className="event-title-group">
          <div className="event-title">
            <h2 className="event-city">{event.city}</h2>
            <span className="event-icao">{event.icao}</span>
          </div>
          <div className="event-subline">
            <span className="event-date">{day(event.target_date)}</span>
            <span className="event-sep" aria-hidden="true">
              ·
            </span>
            <CardClock
              timeZone={extra?.timezone}
              closesAt={extra?.closes_at}
              closed={event.status === "closed"}
              fallbackTime={event.local_time}
            />
          </div>
        </div>
        <div className="ladder-pills">
          {event.positions ? <Pill tone="info">{event.positions} pos</Pill> : null}
          {event.disagreement ? (
            <Pill
              tone="warning"
              title={`An open bracket is priced at least ${Math.round(gapThreshold * 100)} points away from the model`}
            >
              Disagreement
            </Pill>
          ) : null}
          {event.status === "closed" ? null : <OpenTailPill event={event} threshold={threshold} />}
          <EventStatusPill status={event.status} />
        </div>
      </header>
      <div className="event-conditions">
        <div className="condition condition-temp">
          <span className="condition-label">Now</span>
          <span className="condition-value">{temp(event.current_temp, event.unit)}</span>
        </div>
        <div className="condition condition-temp">
          <span className="condition-label">High</span>
          <span className="condition-value">{temp(event.max_so_far, event.unit)}</span>
        </div>
        <div className={`condition${obsTone === "neutral" ? "" : ` ${obsTone}`}`}>
          <span className="condition-label">Obs age</span>
          <span className="condition-value">{ago(event.obs_age_s)}</span>
        </div>
        <div className="condition">
          <span className="condition-label">Analogs</span>
          <span className="condition-value">{event.analog_days}</span>
        </div>
        <div className="condition">
          <span className="condition-label">Exposure</span>
          <span className={`condition-value${event.exposure > 0 ? "" : " muted"}`}>
            {event.exposure > 0 ? money(event.exposure) : "—"}
          </span>
        </div>
      </div>
      <FocusHeld event={event} />
      <TempPanel eventId={event.event_id} defaultOpen />
      {event.brackets.length ? (
        <>
          <div className="ladder-caption">
            <span className="ladder-caption-title">Bracket ladder</span>
            <span className="ladder-caption-legend">
              <span>
                <i className="legend-dot model" />
                Model
              </span>
              <span>
                <i className="legend-dot market" />
                Market
              </span>
            </span>
          </div>
          <LadderTable brackets={event.brackets} gapThreshold={gapThreshold} />
        </>
      ) : (
        <Empty title="No brackets" />
      )}
    </article>
  );
}

/** Nothing to act on: no position and no live quote on any bracket (no obs yet, not started, or finished). */
function isInactive(event: EngineEvent): boolean {
  return (
    !event.positions &&
    !event.brackets.some(
      (bracket) =>
        bracket.yes_bid !== null || bracket.yes_ask !== null || bracket.no_bid !== null || bracket.no_ask !== null,
    )
  );
}

export function TodayPage() {
  const mode = useMode();
  const summary = useQuery({
    queryKey: queryKeys.summary(mode),
    queryFn: () => api.summary(mode),
    refetchInterval: 30_000,
  });
  const events = useQuery({
    queryKey: queryKeys.events(mode),
    queryFn: () => api.events(mode),
    refetchInterval: 30_000,
  });
  const [view, setView] = useState<View>("focus");
  const [railTab, setRailTab] = useState<RailTab>("held");
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const railInit = useRef(false);
  const [search, setSearch] = useState("");
  const [onlyHeld, setOnlyHeld] = useState(false);
  const [onlyAnchored, setOnlyAnchored] = useState(false);
  const [hideClosed, setHideClosed] = useState(true);
  const [showInactive, setShowInactive] = useState(false);
  // The city filter lives in the URL (?city=London) so other pages can link to it.
  const [params, setParams] = useSearchParams();
  const city = params.get("city");
  const setCity = useCallback(
    (next: string | null) =>
      setParams(
        (current) => {
          const updated = new URLSearchParams(current);
          if (next) updated.set("city", next);
          else updated.delete("city");
          return updated;
        },
        { replace: true },
      ),
    [setParams],
  );
  const today = useQuery({ queryKey: queryKeys.today, queryFn: api.today });

  const sortedEvents = useMemo(() => sortTodayEvents(events.data?.events ?? []), [events.data]);
  const ended = useCallback(
    (event: EngineEvent) => eventEnded(event, today.data?.events[event.event_id], Date.now()),
    [today.data],
  );
  const selectedEvent = useMemo(() => {
    if (!sortedEvents.length) return undefined;
    if (selectedEventId) {
      const byId = sortedEvents.find((event) => event.event_id === selectedEventId);
      if (byId && (!city || byId.city === city)) return byId;
    }
    if (city) {
      const byCity = sortedEvents.find((event) => event.city === city);
      if (byCity) return byCity;
    }
    return sortedEvents[0];
  }, [sortedEvents, selectedEventId, city]);

  useEffect(() => {
    if (railInit.current || !events.data) return;
    railInit.current = true;
    const list = events.data.events;
    const cityEvent = city ? sortTodayEvents(list).find((event) => event.city === city) : undefined;
    if (cityEvent) {
      setRailTab(railTabFor(cityEvent, ended(cityEvent)));
      return;
    }
    if (list.some((event) => event.positions > 0)) setRailTab("held");
    else if (list.some((event) => event.anchored && event.positions === 0 && !ended(event))) setRailTab("anchored");
    else setRailTab("all");
  }, [events.data, city, ended]);

  const selectEvent = useCallback(
    (event: EngineEvent, clearSearch = false) => {
      if (clearSearch) setSearch("");
      setSelectedEventId(event.event_id);
      setCity(event.city);
      if (!tabIncludes(railTab, event, ended(event))) setRailTab(railTabFor(event, ended(event)));
    },
    [ended, railTab, setCity],
  );

  const stations = useMemo(
    () =>
      mapStations(
        today.data?.stations ?? [],
        (events.data?.events ?? []).filter((event) => event.positions > 0 || !ended(event)),
      ),
    [ended, today.data, events.data],
  );

  const { visible, inactiveCount } = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const list: EngineEvent[] = [];
    let inactive = 0;
    for (const event of events.data?.events ?? []) {
      if (hideClosed && event.status === "closed" && !event.positions) continue;
      if (onlyHeld && !event.positions) continue;
      if (onlyAnchored && !event.anchored) continue;
      if (needle && !`${event.city} ${event.icao}`.toLowerCase().includes(needle)) continue;
      if (city && event.city !== city) continue;
      if (isInactive(event)) {
        inactive += 1;
        if (!showInactive) continue;
      }
      list.push(event);
    }
    return { visible: sortTodayEvents(list), inactiveCount: inactive };
  }, [events.data, search, onlyHeld, onlyAnchored, hideClosed, showInactive, city]);

  if (summary.isPending) return <LoadingPage cards={3} />;
  if (summary.isError) return <ErrorPanel message={summary.error.message} onRetry={() => void summary.refetch()} />;

  const threshold = events.data?.max_open_tail ?? 0.1;
  const gapThreshold = events.data?.disagreement_gap ?? 0.25;

  return (
    <div className="today-page">
      <TodayHero summary={summary.data} view={view} onView={setView} />

      {view === "focus" ? (
        events.isError ? (
          <ErrorPanel message={events.error.message} onRetry={() => void events.refetch()} />
        ) : events.isPending ? (
          <LoadingPage cards={2} />
        ) : (
          <div className="today-focus-layout">
            <CityRail
              events={sortedEvents}
              extras={today.data?.events}
              selectedEventId={selectedEvent?.event_id}
              search={search}
              onSearch={setSearch}
              tab={railTab}
              onTabChange={setRailTab}
              onSelect={(event) => selectEvent(event)}
            />
            <div className="today-workspace">
              <div className="focus-col">
                {selectedEvent ? (
                  <EventCard
                    key={selectedEvent.event_id}
                    event={selectedEvent}
                    threshold={threshold}
                    gapThreshold={gapThreshold}
                    extra={today.data?.events[selectedEvent.event_id]}
                  />
                ) : (
                  <Card>
                    <Empty
                      title="No events to show"
                      copy={
                        sortedEvents.length
                          ? "No event matches the filters."
                          : "The engine has not published any event state yet."
                      }
                    />
                  </Card>
                )}
              </div>
              <div className="today-side">
                <Card title="Stations" sub="Click a dot to focus that city" className="stations-card" flush>
                  <WorldMap
                    stations={stations}
                    selectedCity={selectedEvent?.city ?? null}
                    onSelect={(next) => {
                      const event = sortedEvents.find((item) => item.city === next);
                      if (event) selectEvent(event, true);
                    }}
                  />
                </Card>
                <Opportunities
                  events={events.data?.events ?? []}
                  gapThreshold={gapThreshold}
                  maxOpenTail={threshold}
                  onSelect={(eventId) => {
                    const event = sortedEvents.find((item) => item.event_id === eventId);
                    if (event) selectEvent(event, true);
                  }}
                />
              </div>
            </div>
          </div>
        )
      ) : events.isError ? (
        <ErrorPanel message={events.error.message} onRetry={() => void events.refetch()} />
      ) : events.isPending ? (
        <LoadingPage cards={2} />
      ) : (
        <Card
          title="All cities"
          sub={`${events.data.events.length} events · ${events.data.cities} cities since ${day(events.data.since)} · click a city to open its ladder`}
          className="cities-card"
          flush
        >
          <div className="cities-toolbar filters">
            {city ? (
              <span className="city-chip">
                {city}
                <button type="button" aria-label="Clear city filter" onClick={() => setCity(null)}>
                  ×
                </button>
              </span>
            ) : null}
            <input
              className="input"
              type="search"
              placeholder="Search city or ICAO"
              aria-label="Search events by city or ICAO"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
            <div className="toggle-group">
              <Toggle checked={onlyHeld} onChange={setOnlyHeld} label="Held only" />
              <Toggle checked={onlyAnchored} onChange={setOnlyAnchored} label="Anchored only" />
              <Toggle checked={hideClosed} onChange={setHideClosed} label="Hide closed" />
              <Toggle checked={showInactive} onChange={setShowInactive} label={`Show inactive (${inactiveCount})`} />
            </div>
          </div>
          {visible.length ? (
            <CitiesTable
              events={visible}
              extras={today.data?.events}
              gapThreshold={gapThreshold}
              onSelect={(event) => {
                selectEvent(event);
                setView("focus");
              }}
            />
          ) : (
            <Empty
              title="No events to show"
              copy={
                events.data.events.length
                  ? "No event matches the filters."
                  : "The engine has not published any event state yet."
              }
            />
          )}
        </Card>
      )}
    </div>
  );
}
