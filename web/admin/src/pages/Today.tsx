import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Bracket, EngineEvent, Summary, TodayEventExtra } from "@/api/types";
import { CardClock } from "@/components/today/Clock";
import { disagrees as bracketDisagrees, mapStations } from "@/components/today/model";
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
  SideTag,
  Toggle,
  eventStatusLabel,
} from "@/components/ui";
import {
  ago,
  cents,
  centsValue,
  day,
  duration,
  money,
  pct,
  pnlClass,
  prob,
  shares,
  signedMoney,
  temp,
} from "@/lib/format";
import { useMode } from "@/lib/mode";

const STALE_CYCLE_S = 10 * 60;

function SummaryStrip({ summary }: { summary: Summary }) {
  const { kpis, last_cycle: cycle } = summary;
  const cycleTone = !cycle ? "warn" : cycle.halted ? "alert" : (cycle.age_s ?? 0) > STALE_CYCLE_S ? "warn" : "";
  const cycleSub = !cycle
    ? "no cycles recorded"
    : cycle.halted
      ? "HALTED"
      : cycle.errors.length
        ? `${cycle.errors.length} error${cycle.errors.length === 1 ? "" : "s"} · #${cycle.cycle_id}`
        : `#${cycle.cycle_id} · ${duration(cycle.duration_s)}`;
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
        sub={`${kpis.orders_today} orders · ${kpis.fills_today} fills today`}
      />
      <Kpi label="Last cycle" value={cycle ? ago(cycle.age_s) : "—"} tone={cycleTone} sub={cycleSub} />
    </KpiStrip>
  );
}

function Quote({ bid, ask }: { bid: number | null; ask: number | null }) {
  return (
    <>
      <span className="bid">{centsValue(bid)}</span>
      <span className="sep">/</span>
      <span className="ask">{centsValue(ask)}</span>
    </>
  );
}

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
  const width = (value: number | null) => `${Math.min(100, Math.max(0, (value ?? 0) * 100))}%`;
  return (
    <tr className={classes}>
      <td className="ladder-label" title={bracket.label}>
        {resolved ? (
          <span className={`resolved ${bracket.resolved_yes ? "yes" : "no"}`} title="Resolved outcome">
            {bracket.resolved_yes ? "YES" : "NO"}
          </span>
        ) : null}
        {bracket.label}
      </td>
      <td
        className={`bars-cell${disagrees ? " disagree" : ""}`}
        title={
          `Model p ${prob(bracket.p)} · lcb ${prob(bracket.p_lcb)} · market ${prob(bracket.market_p)}` +
          (disagrees ? ` · disagree by ${Math.round(Math.abs(bracket.gap ?? 0) * 100)} points` : "")
        }
      >
        <div className="pbars">
          <span className="pbar model">
            <i style={{ width: width(bracket.p) }} />
          </span>
          <span className="v mono">{prob(bracket.p)}</span>
          <span className="pbar market">
            <i style={{ width: width(bracket.market_p) }} />
          </span>
          <span className="v market mono">{prob(bracket.market_p)}</span>
        </div>
      </td>
      <td className="num muted lcb-cell">{prob(bracket.p_lcb)}</td>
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
    `The engine only opens positions when the open tail is ≤ ${pct(threshold)} (anchored day).`;
  return event.anchored ? (
    <Pill tone="ok" title={title}>
      Anchored {pct(event.open_tail, 0)}
    </Pill>
  ) : (
    <Pill tone="warning" title={title}>
      Open {pct(event.open_tail, 0)}
    </Pill>
  );
}

function EventCard({
  event,
  threshold,
  gapThreshold,
  extra,
  focused,
}: {
  event: EngineEvent;
  threshold: number;
  gapThreshold: number;
  extra: TodayEventExtra | undefined;
  focused: boolean;
}) {
  const obsTone = event.obs_age_s === null ? "critical" : event.obs_age_s > 3 * 3600 ? "warning" : "neutral";
  return (
    <article
      id={`event-${event.event_id}`}
      className={`ladder-card status-${event.status} ${event.positions ? "has-position" : ""}${focused ? " focused" : ""}`}
    >
      <header className="ladder-head">
        <div className="ladder-title">
          <span className="ladder-city">{event.city}</span>
          <span className="mono muted">{event.icao}</span>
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
      <div className="ladder-facts">
        <span>
          High <strong className="mono">{temp(event.max_so_far, event.unit)}</strong>
        </span>
        <span>
          Now <strong className="mono">{temp(event.current_temp, event.unit)}</strong>
        </span>
        <span className={obsTone === "neutral" ? "" : `${obsTone}-text`}>
          Obs <span className="mono">{ago(event.obs_age_s)}</span>
        </span>
        <span>
          Analogs <span className="mono">{event.analog_days}</span>
        </span>
        {event.exposure > 0 ? (
          <span>
            Exposure <strong className="mono">{money(event.exposure)}</strong>
          </span>
        ) : null}
      </div>
      {event.brackets.length ? (
        <table className="ladder">
          <thead>
            <tr>
              <th>Bracket</th>
              <th
                className="num col-bars"
                title={`Model probability (blue) vs market-implied YES probability (%): mid of the YES bid/ask, else 1 − mid of the NO bid/ask. Amber when they disagree by ≥ ${Math.round(gapThreshold * 100)} points.`}
              >
                Model · Mkt %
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
            {event.brackets.map((bracket) => (
              <BracketRow key={bracket.market_id ?? bracket.label} bracket={bracket} gapThreshold={gapThreshold} />
            ))}
          </tbody>
        </table>
      ) : (
        <Empty title="No brackets" />
      )}
      <TempPanel eventId={event.event_id} />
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

  useEffect(() => {
    if (!focusId) return;
    document.getElementById(`event-${focusId}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    const timer = window.setTimeout(() => setFocusId(null), 2500);
    return () => window.clearTimeout(timer);
  }, [focusId]);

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
    // Held events first, then the ones the engine can trade (anchored), then the rest; newest day first per city.
    const rank = (event: EngineEvent) => (event.positions ? 0 : event.anchored ? 1 : isInactive(event) ? 3 : 2);
    list.sort(
      (a, b) =>
        rank(a) - rank(b) || a.city.localeCompare(b.city) || b.target_date.localeCompare(a.target_date),
    );
    return { visible: list, inactiveCount: inactive };
  }, [events.data, search, onlyHeld, onlyAnchored, hideClosed, showInactive, city]);

  if (summary.isPending) return <LoadingPage cards={3} />;
  if (summary.isError) return <ErrorPanel message={summary.error.message} onRetry={() => void summary.refetch()} />;

  const bankroll = summary.data.kpis.bankroll;
  const statusCounts = Object.entries(events.data?.status_counts ?? {}).sort((a, b) => b[1] - a[1]);
  const anchoredCount = events.data?.events.filter((event) => event.anchored && event.status !== "closed").length ?? 0;
  const threshold = events.data?.max_open_tail ?? 0.1;
  const gapThreshold = events.data?.disagreement_gap ?? 0.25;

  return (
    <>
      <PageHead
        title="Today"
        sub="Engine status, equity and bracket ladders per event."
        right={
          <span className="muted">
            Updated {summary.dataUpdatedAt ? new Date(summary.dataUpdatedAt).toISOString().slice(11, 19) : "—"} UTC
          </span>
        }
      />
      <SummaryStrip summary={summary.data} />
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
        <Card title="Equity curve" sub="Equity at the end of each cycle (downsampled)" flush>
          <LineChart
            label="Equity curve"
            series={series}
            height={200}
            yFormat={(value) => money(value)}
            xFormat={xFormat}
            reference={bankroll ? { y: bankroll, label: `bankroll ${money(bankroll)}` } : undefined}
            empty="The engine has not recorded any cycles in this mode yet."
          />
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
        <div className="filters">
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
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          <Toggle checked={onlyHeld} onChange={setOnlyHeld} label="Held only" />
          <Toggle checked={onlyAnchored} onChange={setOnlyAnchored} label="Anchored only" />
          <Toggle checked={hideClosed} onChange={setHideClosed} label="Hide closed" />
          <Toggle checked={showInactive} onChange={setShowInactive} label={`Show inactive (${inactiveCount})`} />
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
  );
}
