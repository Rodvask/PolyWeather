import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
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

const DAY_TICK = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", month: "short", day: "numeric" });

/** The equity curve drawn like a barograph trace on chart paper. */
function Barograph({ curve, bankroll }: { curve: Summary["curve"]; bankroll: number | null }) {
  const points = useMemo(
    () => curve.flatMap((point) => (point.equity === null ? [] : [{ at: point.at, equity: point.equity }])),
    [curve],
  );
  if (!points.length) return <div className="barograph-empty">The trace starts with the first engine cycle.</div>;
  const values = points.map((point) => point.equity);
  const reference = bankroll === null ? values : [...values, bankroll];
  let low = Math.min(...reference);
  let high = Math.max(...reference);
  if (high - low < 1e-9) {
    low -= 1;
    high += 1;
  }
  const span = high - low;
  low -= span * 0.12;
  high += span * 0.12;
  const width = 1000;
  const height = 100;
  const xs = (index: number) => (points.length === 1 ? 50 : (index / (points.length - 1)) * 100);
  const ys = (value: number) => (1 - (value - low) / (high - low)) * 100;
  const line = points
    .map((point, index) => `${index ? "L" : "M"}${((xs(index) * width) / 100).toFixed(1)} ${ys(point.equity).toFixed(2)}`)
    .join(" ");
  const area = points.length > 1 ? `${line} L${width} ${height} L0 ${height} Z` : "";
  const last = points.length - 1;
  const ticks: { label: string; x: number }[] = [];
  let previous = "";
  points.forEach((point, index) => {
    const label = DAY_TICK.format(new Date(point.at));
    if (label !== previous) ticks.push({ label, x: xs(index) });
    previous = label;
  });
  const shown = ticks.length > 8 ? ticks.filter((_, index) => index % Math.ceil(ticks.length / 8) === 0) : ticks;
  return (
    <div className="barograph" role="img" aria-label={`Equity trace ending at ${money(values[last])}`}>
      <svg className="barograph-svg" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" aria-hidden="true">
        <defs>
          <linearGradient id="barograph-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="currentColor" stopOpacity="0.22" />
            <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
          </linearGradient>
        </defs>
        {bankroll !== null ? (
          <line className="barograph-ref" x1="0" x2={width} y1={ys(bankroll)} y2={ys(bankroll)} vectorEffect="non-scaling-stroke" />
        ) : null}
        {area ? <path className="barograph-area" d={area} /> : null}
        {points.length > 1 ? <path className="barograph-line" d={line} vectorEffect="non-scaling-stroke" /> : null}
      </svg>
      {bankroll !== null ? (
        <span className="barograph-ref-label" style={{ top: `${ys(bankroll)}%` }}>
          Bankroll {money(bankroll)}
        </span>
      ) : null}
      <span className="barograph-dot" style={{ left: `${xs(last)}%`, top: `${ys(values[last])}%` }} />
      <div className="barograph-ticks" aria-hidden="true">
        {shown.map((tick) => (
          <span key={tick.label} style={{ left: `${tick.x}%` }}>
            {tick.label}
          </span>
        ))}
      </div>
    </div>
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
            <span>{summary.mode === "live" ? "Live account" : "Paper account"}</span>
            <span className="hero-date">{day(summary.now.slice(0, 10))}</span>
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
      <div className="hero-chart">
        <div className="hero-equity-copy">
          <span className="hero-metric-label">Equity</span>
          <strong>{money(kpis.equity)}</strong>
          <span className="hero-equity-delta">
            {kpis.total_pnl === null ? (
              <span className="muted">No account recorded yet</span>
            ) : (
              <>
                <Pnl value={kpis.total_pnl} />
                <span className="hero-return">
                  <Pnl value={kpis.total_return} kind="pct" /> since start
                </span>
              </>
            )}
          </span>
        </div>
        <Barograph curve={summary.curve} bankroll={kpis.bankroll} />
      </div>
      <div className="hero-body">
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

type Mercury = { level: "empty" | "filled" | "top"; t: number; bulb: boolean };

/** Thermometer cell: the column fills up to the bracket holding the day's high. */
function MercuryCell({ mercury }: { mercury: Mercury }) {
  return (
    <td className={`mercury-cell ${mercury.level}${mercury.bulb ? " bulb" : ""}`} aria-hidden="true">
      <span className="tube" style={{ "--t": mercury.t } as CSSProperties} />
      {mercury.bulb ? <span className="tube-bulb" /> : null}
    </td>
  );
}

const barWidth = (value: number | null) => `${Math.min(100, Math.max(0, (value ?? 0) * 100))}%`;

function BracketRow({ bracket, gapThreshold, mercury }: { bracket: Bracket; gapThreshold: number; mercury: Mercury }) {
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
      <MercuryCell mercury={mercury} />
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
function FoldRow({
  brackets,
  open,
  onToggle,
  mercury,
}: {
  brackets: Bracket[];
  open: boolean;
  onToggle: () => void;
  mercury: Mercury;
}) {
  const first = shortBracketLabel(brackets[0].label);
  const last = shortBracketLabel(brackets[brackets.length - 1].label);
  return (
    <tr className={`fold-row${open ? " open" : ""}`}>
      <MercuryCell mercury={mercury} />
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
  // Brackets arrive coldest first; the thermometer reads hottest at the top.
  const index = useMemo(() => new Map(brackets.map((bracket, position) => [bracket.market_id, position])), [brackets]);
  const level = useMemo(() => {
    let top = -1;
    brackets.forEach((bracket, position) => {
      if (bracket.contains_max || bracket.dead) top = Math.max(top, position);
      if (bracket.contains_max) top = position;
    });
    return top;
  }, [brackets]);
  const mercuryOf = (from: number, to: number): Omit<Mercury, "bulb"> => {
    if (level < 0 || from > level) return { level: "empty", t: 0 };
    return { level: to >= level ? "top" : "filled", t: level > 0 ? Math.min(to, level) / level : 1 };
  };
  type Row =
    | { kind: "row"; bracket: Bracket; from: number; to: number }
    | { kind: "fold"; key: string; brackets: Bracket[]; from: number; to: number };
  const rows: Row[] = [];
  for (const segment of [...segments].reverse()) {
    if (segment.kind === "row") {
      const position = index.get(segment.bracket.market_id) ?? 0;
      rows.push({ kind: "row", bracket: segment.bracket, from: position, to: position });
      continue;
    }
    const positions = segment.brackets.map((bracket) => index.get(bracket.market_id) ?? 0);
    const from = Math.min(...positions);
    const to = Math.max(...positions);
    if (open.has(segment.key)) {
      for (const bracket of [...segment.brackets].reverse()) {
        const position = index.get(bracket.market_id) ?? 0;
        rows.push({ kind: "row", bracket, from: position, to: position });
      }
    }
    rows.push({ kind: "fold", key: segment.key, brackets: segment.brackets, from, to });
  }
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
            <th className="col-mercury" aria-label="Thermometer" />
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
          {rows.map((row, index) => {
            const mercury = { ...mercuryOf(row.from, row.to), bulb: index === rows.length - 1 };
            if (row.kind === "row") {
              return (
                <BracketRow key={row.bracket.market_id} bracket={row.bracket} gapThreshold={gapThreshold} mercury={mercury} />
              );
            }
            return (
              <FoldRow
                key={row.key}
                brackets={row.brackets}
                open={open.has(row.key)}
                onToggle={() => toggle(row.key)}
                mercury={mercury}
              />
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
