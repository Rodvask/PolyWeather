import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Bracket, EngineEvent, Summary, TodayEventExtra } from "@/api/types";
import { CardClock } from "@/components/today/Clock";
import { CityRail } from "@/components/today/CityRail";
import { StatusBanner } from "@/components/today/StatusBanner";
import {
  disagrees as bracketDisagrees,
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
import { curveSeries, LineChart, timeAxisFormat } from "@/components/charts";
import {
  Card,
  Empty,
  ErrorPanel,
  EventStatusPill,
  Kpi,
  KpiStrip,
  LoadingPage,
  PageHead,
  Pill,
  Pnl,
  Segmented,
  SideTag,
  Toggle,
  eventStatusLabel,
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

const MIN_CHART_HEIGHT = 200;
type View = "focus" | "all";

/**
 * Gives a chart the height its card is stretched to (the overview row matches
 * the map card), never less than MIN_CHART_HEIGHT. The chart sits absolutely
 * inside the measured box, so its own height never feeds back into the row.
 */
function FillChart({ children }: { children: (height: number) => ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(MIN_CHART_HEIGHT);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const observer = new ResizeObserver((entries) => {
      const next = Math.max(MIN_CHART_HEIGHT, Math.floor(entries[0]?.contentRect.height ?? 0));
      setHeight((current) => (current === next ? current : next));
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return (
    <div className="fill-chart" ref={ref}>
      <div className="fill-chart-inner">{children(height)}</div>
    </div>
  );
}

function SummaryStrip({ summary }: { summary: Summary }) {
  const { kpis } = summary;
  const cycle = summary.last_cycle;
  return (
    <KpiStrip>
      <Kpi
        label="Equity"
        value={money(kpis.equity)}
        sub={
          kpis.total_pnl === null ? (
            "no account recorded"
          ) : (
            <>
              <Pnl value={kpis.total_pnl} /> <Pnl value={kpis.total_return} kind="pct" />
            </>
          )
        }
      />
      <Kpi label="Cash" value={money(kpis.cash)} sub={`bankroll ${money(kpis.bankroll)}`} />
      <Kpi
        label="Exposure"
        value={money(kpis.exposure)}
        sub={kpis.equity ? `${pct(kpis.exposure / kpis.equity)} of equity` : undefined}
      />
      <Kpi
        label="Unrealized P&L"
        value={signedMoney(kpis.unrealized_pnl)}
        tone={pnlClass(kpis.unrealized_pnl)}
        sub={kpis.unmarked_positions ? `${kpis.unmarked_positions} unmarked (at cost)` : `mark ${money(kpis.mark_value)}`}
      />
      <Kpi
        label="P&L today (UTC)"
        value={signedMoney(kpis.pnl_today)}
        tone={pnlClass(kpis.pnl_today)}
        sub={
          <>
            realized <Pnl value={kpis.realized_today} />
          </>
        }
      />
      <Kpi label="Total realized" value={signedMoney(kpis.realized_pnl)} tone={pnlClass(kpis.realized_pnl)} />
      <Kpi
        label="Open positions"
        value={kpis.open_positions}
        sub={`${kpis.orders_today} orders · ${kpis.fills_today} fills today${cycle ? ` · cycle #${cycle.cycle_id}` : ""}`}
      />
    </KpiStrip>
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
              lcb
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

function OpenTailPill({ event, threshold }: { event: EngineEvent; threshold: number }) {
  if (event.open_tail === null) {
    return (
      <Pill tone="neutral" title="Not enough analog days to measure the open tail">
        Tail —
      </Pill>
    );
  }
  const title =
    `Open tail: ${pct(event.open_tail)} of analog days still rose ≥3 °F / ≥2 °C after this local time. ` +
    `The engine only opens positions when the open tail is ≤ ${pct(threshold)} (anchored day) and the latest ` +
    "report is below the day's high.";
  if (event.anchored) {
    return (
      <Pill tone="ok" title={title}>
        Anchored {pct(event.open_tail, 0)}
      </Pill>
    );
  }
  if (event.open_tail <= threshold && event.high_turned === false) {
    return (
      <Pill tone="warning" title={title}>
        At high
      </Pill>
    );
  }
  return (
    <Pill tone="warning" title={title}>
      Open {pct(event.open_tail, 0)}
    </Pill>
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
  focused,
  focusMode = false,
}: {
  event: EngineEvent;
  threshold: number;
  gapThreshold: number;
  extra: TodayEventExtra | undefined;
  focused: boolean;
  focusMode?: boolean;
}) {
  const obsTone = event.obs_age_s === null ? "critical" : event.obs_age_s > 3 * 3600 ? "warning" : "neutral";
  const ladder = event.brackets.length ? (
    <LadderTable brackets={event.brackets} gapThreshold={gapThreshold} />
  ) : (
    <Empty title="No brackets" />
  );
  return (
    <article
      id={`event-${event.event_id}`}
      className={`ladder-card status-${event.status} ${event.positions ? "has-position" : ""}${focused ? " focused" : ""}${focusMode ? " focus-card" : ""}`}
    >
      <header className="ladder-head">
        <div className="ladder-title">
          <span className="ladder-name">
            <span className="ladder-city">{event.city}</span>
            <span className="ladder-icao">{event.icao}</span>
          </span>
          <span className="ladder-date">{day(event.target_date)}</span>
          <CardClock
            timeZone={extra?.timezone}
            closesAt={extra?.closes_at}
            closed={event.status === "closed"}
            fallbackTime={event.local_time}
          />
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
      <dl className="ladder-facts">
        <div>
          <dt>High</dt>
          <dd>{temp(event.max_so_far, event.unit)}</dd>
        </div>
        <div>
          <dt>Now</dt>
          <dd>{temp(event.current_temp, event.unit)}</dd>
        </div>
        <div className={obsTone === "neutral" ? "" : `${obsTone}-text`}>
          <dt>Obs age</dt>
          <dd>{ago(event.obs_age_s)}</dd>
        </div>
        <div>
          <dt>Analogs</dt>
          <dd>{event.analog_days}</dd>
        </div>
        <div>
          <dt>Exposure</dt>
          <dd className={event.exposure > 0 ? "" : "muted"}>{event.exposure > 0 ? money(event.exposure) : "—"}</dd>
        </div>
      </dl>
      {focusMode ? (
        <>
          <FocusHeld event={event} />
          <TempPanel eventId={event.event_id} defaultOpen />
          {ladder}
        </>
      ) : (
        <>
          {ladder}
          <TempPanel eventId={event.event_id} />
        </>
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
  const [focusId, setFocusId] = useState<string | null>(null);
  const today = useQuery({ queryKey: queryKeys.today, queryFn: api.today });

  const sortedEvents = useMemo(() => sortTodayEvents(events.data?.events ?? []), [events.data]);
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
      setRailTab(railTabFor(cityEvent));
      return;
    }
    if (list.some((event) => event.positions > 0)) setRailTab("held");
    else if (list.some((event) => event.anchored && event.positions === 0)) setRailTab("anchored");
    else setRailTab("all");
  }, [events.data, city]);

  useEffect(() => {
    if (!focusId) return;
    document.getElementById(`event-${focusId}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    const timer = window.setTimeout(() => setFocusId(null), 2500);
    return () => window.clearTimeout(timer);
  }, [focusId]);

  const selectEvent = useCallback(
    (event: EngineEvent, clearSearch = false) => {
      if (clearSearch) setSearch("");
      setSelectedEventId(event.event_id);
      setCity(event.city);
      if (!tabIncludes(railTab, event)) setRailTab(railTabFor(event));
    },
    [railTab, setCity],
  );

  const stations = useMemo(
    () => mapStations(today.data?.stations ?? [], events.data?.events ?? []),
    [today.data, events.data],
  );

  const curve = useMemo(() => curveSeries(summary.data?.curve ?? []), [summary.data]);
  const series = useMemo(() => [{ label: "Equity", points: curve, tone: "accent" as const, area: true }], [curve]);
  const xFormat = useMemo(() => timeAxisFormat(curve), [curve]);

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

  const kpis = summary.data.kpis;
  const bankroll = kpis.bankroll;
  const statusCounts = Object.entries(events.data?.status_counts ?? {}).sort((a, b) => b[1] - a[1]);
  const anchoredCount = events.data?.events.filter((event) => event.anchored && event.status !== "closed").length ?? 0;
  const threshold = events.data?.max_open_tail ?? 0.1;
  const gapThreshold = events.data?.disagreement_gap ?? 0.25;
  const updated = summary.dataUpdatedAt ? new Date(summary.dataUpdatedAt).toISOString().slice(11, 19) : "—";

  return (
    <div className="today-page">
      <PageHead
        title="Today"
        sub="Engine status, equity and bracket ladders per event."
        right={
          <>
            <span className="muted">Updated {updated} UTC</span>
            <Segmented
              label="Today view"
              value={view}
              onChange={setView}
              options={[
                { value: "focus", label: "Focus" },
                { value: "all", label: "All cities" },
              ]}
            />
          </>
        }
      />
      <StatusBanner summary={summary.data} />
      <SummaryStrip summary={summary.data} />

      {view === "focus" ? (
        events.isError ? (
          <ErrorPanel message={events.error.message} onRetry={() => void events.refetch()} />
        ) : events.isPending ? (
          <LoadingPage cards={2} />
        ) : (
          <div className="today-workspace">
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
            <div className="focus-col">
              {selectedEvent ? (
                <EventCard
                  key={selectedEvent.event_id}
                  event={selectedEvent}
                  threshold={threshold}
                  gapThreshold={gapThreshold}
                  extra={today.data?.events[selectedEvent.event_id]}
                  focused={false}
                  focusMode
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
              <Card
                title="Equity"
                sub={`End of each cycle · bankroll ${money(bankroll)}`}
                className="side-equity-card"
              >
                <div className="side-equity-top">
                  <strong>{money(kpis.equity)}</strong>
                  <Pnl value={kpis.total_return} kind="pct" />
                </div>
                <LineChart
                  label="Equity curve"
                  series={series}
                  height={158}
                  yFormat={(value) => money(value)}
                  xFormat={xFormat}
                  reference={bankroll ? { y: bankroll, label: `bankroll ${money(bankroll)}` } : undefined}
                  empty="The engine has not recorded any cycles in this mode yet."
                />
              </Card>
              <Opportunities
                events={events.data?.events ?? []}
                gapThreshold={gapThreshold}
                maxOpenTail={threshold}
                compact
                onSelect={(eventId) => {
                  const event = sortedEvents.find((item) => item.event_id === eventId);
                  if (event) selectEvent(event, true);
                }}
              />
              <Card title="Stations" sub="Most actionable state per station; click a dot to focus it" flush>
                <WorldMap
                  stations={stations}
                  selectedCity={selectedEvent?.city ?? null}
                  onSelect={(next) => {
                    const event = sortedEvents.find((item) => item.city === next);
                    if (event) selectEvent(event, true);
                  }}
                />
              </Card>
            </div>
          </div>
        )
      ) : (
        <>
          <Opportunities
            events={events.data?.events ?? []}
            gapThreshold={gapThreshold}
            maxOpenTail={threshold}
            onSelect={(eventId) => {
              if (!visible.some((event) => event.event_id === eventId)) {
                setCity(null);
                setSearch("");
                setOnlyHeld(false);
                setShowInactive(true);
              }
              setFocusId(eventId);
            }}
          />
          <div className="today-overview">
            <Card title="Equity curve" sub="Equity at the end of each cycle (downsampled)" flush className="equity-card">
              <FillChart>
                {(height) => (
                  <LineChart
                    label="Equity curve"
                    series={series}
                    height={height}
                    yFormat={(value) => money(value)}
                    xFormat={xFormat}
                    reference={bankroll ? { y: bankroll, label: `bankroll ${money(bankroll)}` } : undefined}
                    empty="The engine has not recorded any cycles in this mode yet."
                  />
                )}
              </FillChart>
            </Card>
            <Card title="Stations" sub="Most actionable state per station; click a dot to show only that city" flush>
              <WorldMap
                stations={stations}
                selectedCity={city}
                onSelect={(next) => setCity(city === next ? null : next)}
              />
            </Card>
          </div>

          <div className="section-bar">
            <div className="section-title">
              <h2>Events</h2>
              <div className="section-counts">
                <span className="muted">
                  {events.data ? `${events.data.events.length} events · ${events.data.cities} cities` : "loading…"}
                </span>
                {statusCounts.map(([status, count]) => (
                  <span key={status} className="status-count">
                    {eventStatusLabel(status)} <strong className="mono">{count}</strong>
                  </span>
                ))}
                <span
                  className="status-count"
                  title={`The engine only opens positions when the open tail is ≤ ${pct(threshold)}`}
                >
                  Anchored <strong className="mono">{anchoredCount}</strong>
                  <span className="muted">(tail ≤ {pct(threshold, 0)})</span>
                </span>
              </div>
            </div>
            <div className="filters events-toolbar">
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
          </div>
          {events.isError ? (
            <ErrorPanel message={events.error.message} onRetry={() => void events.refetch()} />
          ) : events.isPending ? (
            <LoadingPage cards={2} />
          ) : visible.length ? (
            <div className="ladder-grid">
              {visible.map((event) => (
                <EventCard
                  key={event.event_id}
                  event={event}
                  threshold={threshold}
                  gapThreshold={gapThreshold}
                  extra={today.data?.events[event.event_id]}
                  focused={event.event_id === focusId}
                />
              ))}
            </div>
          ) : (
            <Card>
              <Empty
                title="No events to show"
                copy={
                  events.data.events.length
                    ? "No event matches the filters."
                    : "The engine has not published any event state yet."
                }
              />
            </Card>
          )}
        </>
      )}
    </div>
  );
}
