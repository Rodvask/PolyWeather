import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Bracket, EngineEvent, Summary } from "@/api/types";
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
    ? "sin ciclos registrados"
    : cycle.halted
      ? "DETENIDO"
      : cycle.errors.length
        ? `${cycle.errors.length} error${cycle.errors.length === 1 ? "" : "es"} · #${cycle.cycle_id}`
        : `#${cycle.cycle_id} · ${duration(cycle.duration_s)}`;
  return (
    <KpiStrip>
      <Kpi
        label="Equity"
        value={money(kpis.equity)}
        sub={
          kpis.total_pnl === null ? (
            "sin cuenta registrada"
          ) : (
            <>
              <Pnl value={kpis.total_pnl} /> <Pnl value={kpis.total_return} kind="pct" />
            </>
          )
        }
      />
      <Kpi label="Caja" value={money(kpis.cash)} sub={`bankroll ${money(kpis.bankroll)}`} />
      <Kpi
        label="Exposición"
        value={money(kpis.exposure)}
        sub={kpis.equity ? `${pct(kpis.exposure / kpis.equity)} del equity` : undefined}
      />
      <Kpi
        label="P&L no realizado"
        value={signedMoney(kpis.unrealized_pnl)}
        tone={pnlClass(kpis.unrealized_pnl)}
        sub={kpis.unmarked_positions ? `${kpis.unmarked_positions} sin marca (a coste)` : `marca ${money(kpis.mark_value)}`}
      />
      <Kpi
        label="P&L hoy (UTC)"
        value={signedMoney(kpis.pnl_today)}
        tone={pnlClass(kpis.pnl_today)}
        sub={
          <>
            realizado <Pnl value={kpis.realized_today} />
          </>
        }
      />
      <Kpi
        label="Realizado total"
        value={signedMoney(kpis.realized_pnl)}
        tone={pnlClass(kpis.realized_pnl)}
      />
      <Kpi
        label="Posiciones abiertas"
        value={kpis.open_positions}
        sub={`${kpis.orders_today} órdenes hoy · ${kpis.fills_today} ejecutadas`}
      />
      <Kpi label="Último ciclo" value={cycle ? ago(cycle.age_s) : "—"} tone={cycleTone} sub={cycleSub} />
    </KpiStrip>
  );
}

function BracketRow({ bracket }: { bracket: Bracket }) {
  const classes = [
    bracket.dead || bracket.resolved_yes === false ? "dead" : "",
    bracket.contains_max ? "hit" : "",
    bracket.positions.length ? "held" : "",
    bracket.resolved_yes === true ? "won" : "",
  ]
    .filter(Boolean)
    .join(" ");
  const p = bracket.p ?? 0;
  return (
    <tr className={classes}>
      <td className="ladder-label">
        {bracket.label}
        {bracket.resolved_yes !== null && bracket.resolved_yes !== undefined ? (
          <span className={`resolved ${bracket.resolved_yes ? "yes" : "no"}`} title="Resultado resuelto">
            {bracket.resolved_yes ? "SÍ" : "NO"}
          </span>
        ) : null}
      </td>
      <td className="num prob-cell">
        <span className="prob-bar" style={{ width: `${Math.min(100, Math.max(0, p * 100))}%` }} />
        <span className="prob-value">{prob(bracket.p)}</span>
      </td>
      <td className="num muted">{prob(bracket.p_lcb)}</td>
      <td className="num quote">
        <span className="bid">{cents(bracket.yes_bid)}</span>
        <span className="sep">/</span>
        <span className="ask">{cents(bracket.yes_ask)}</span>
      </td>
      <td className="num quote">
        <span className="bid">{cents(bracket.no_bid)}</span>
        <span className="sep">/</span>
        <span className="ask">{cents(bracket.no_ask)}</span>
      </td>
      <td className="num position-cell">
        {bracket.positions.map((position) => (
          <div key={position.side} title={`P&L no realizado ${signedMoney(position.unrealized_pnl)}`}>
            <SideTag side={position.side} /> {shares(position.shares)} @ {cents(position.avg_cost)}
            {position.unrealized_pnl !== null ? (
              <span className={`pnl ${pnlClass(position.unrealized_pnl)}`}> {signedMoney(position.unrealized_pnl)}</span>
            ) : null}
          </div>
        ))}
      </td>
    </tr>
  );
}

function OpenTailPill({ event, threshold }: { event: EngineEvent; threshold: number }) {
  if (event.open_tail === null) {
    return (
      <Pill tone="neutral" title="Sin análogos suficientes para medir la cola">
        Cola —
      </Pill>
    );
  }
  const title = `${pct(event.open_tail)} de los días análogos aún subieron ≥3 °F / ≥2 °C desde esta hora; el motor abre posiciones con ≤ ${pct(threshold)}`;
  return event.anchored ? (
    <Pill tone="ok" title={title}>
      Día anclado {pct(event.open_tail, 0)}
    </Pill>
  ) : (
    <Pill tone="warning" title={title}>
      Abierto {pct(event.open_tail, 0)}
    </Pill>
  );
}

function EventBlock({ event, threshold }: { event: EngineEvent; threshold: number }) {
  const obsTone = event.obs_age_s === null ? "critical" : event.obs_age_s > 3 * 3600 ? "warning" : "neutral";
  return (
    <div className={`ladder-event status-${event.status}`}>
      <div className="ladder-event-head">
        <div className="ladder-when">
          <strong>{day(event.target_date)}</strong>
          <span className="mono">{event.local_time} local</span>
        </div>
        <div className="ladder-pills">
          {event.status === "closed" ? null : <OpenTailPill event={event} threshold={threshold} />}
          <EventStatusPill status={event.status} />
        </div>
      </div>
      <div className="ladder-facts">
        <span>
          Máx <strong className="mono">{temp(event.max_so_far, event.unit)}</strong>
        </span>
        <span>
          Actual <strong className="mono">{temp(event.current_temp, event.unit)}</strong>
        </span>
        <span className={obsTone === "neutral" ? "" : `${obsTone}-text`}>
          Obs <span className="mono">{ago(event.obs_age_s)}</span>
        </span>
        <span>
          Análogos <span className="mono">{event.analog_days}</span>
        </span>
        {event.exposure > 0 ? (
          <span>
            Expo <strong className="mono">{money(event.exposure)}</strong>
          </span>
        ) : null}
      </div>
      {event.brackets.length ? (
        <table className="ladder">
          <thead>
            <tr>
              <th>Rango</th>
              <th className="num">p %</th>
              <th className="num">lcb</th>
              <th className="num">YES b/a</th>
              <th className="num">NO b/a</th>
              <th className="num">Posición</th>
            </tr>
          </thead>
          <tbody>
            {event.brackets.map((bracket) => (
              <BracketRow key={bracket.market_id ?? bracket.label} bracket={bracket} />
            ))}
          </tbody>
        </table>
      ) : (
        <Empty title="Sin brackets" />
      )}
    </div>
  );
}

function CityCard({ city, events, threshold }: { city: string; events: EngineEvent[]; threshold: number }) {
  const held = events.reduce((total, event) => total + event.positions, 0);
  return (
    <article className={`ladder-card ${held ? "has-position" : ""}`}>
      <header className="ladder-head">
        <div>
          <span className="ladder-city">{city}</span>
          <span className="mono muted ladder-icao">{events[0].icao}</span>
        </div>
        {held ? <Pill tone="info">{held} pos.</Pill> : null}
      </header>
      {events.map((event) => (
        <EventBlock key={event.event_id} event={event} threshold={threshold} />
      ))}
    </article>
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

  const curve = useMemo(() => curveSeries(summary.data?.curve ?? []), [summary.data]);
  const series = useMemo(() => [{ label: "Equity", points: curve, tone: "accent" as const, area: true }], [curve]);
  const xFormat = useMemo(() => timeAxisFormat(curve), [curve]);

  const cities = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const groups = new Map<string, EngineEvent[]>();
    for (const event of events.data?.events ?? []) {
      if (hideClosed && event.status === "closed" && !event.positions) continue;
      if (onlyHeld && !event.positions) continue;
      if (onlyAnchored && !event.anchored) continue;
      if (needle && !`${event.city} ${event.icao}`.toLowerCase().includes(needle)) continue;
      const list = groups.get(event.city) ?? [];
      list.push(event);
      groups.set(event.city, list);
    }
    // Held cities first, then the ones the engine can trade (anchored), then the rest.
    const rank = (list: EngineEvent[]) =>
      list.some((event) => event.positions) ? 0 : list.some((event) => event.anchored) ? 1 : 2;
    return [...groups.entries()].sort(([cityA, a], [cityB, b]) => rank(a) - rank(b) || cityA.localeCompare(cityB));
  }, [events.data, search, onlyHeld, onlyAnchored, hideClosed]);

  if (summary.isPending) return <LoadingPage cards={3} />;
  if (summary.isError) return <ErrorPanel message={summary.error.message} onRetry={() => void summary.refetch()} />;

  const bankroll = summary.data.kpis.bankroll;
  const statusCounts = Object.entries(events.data?.status_counts ?? {}).sort((a, b) => b[1] - a[1]);
  const anchoredCount = events.data?.events.filter((event) => event.anchored && event.status !== "closed").length ?? 0;
  const threshold = events.data?.max_open_tail ?? 0.1;

  return (
    <>
      <PageHead
        title="Hoy"
        sub="Estado del motor, equity y escaleras de brackets por ciudad."
        right={<span className="muted">Actualizado {summary.dataUpdatedAt ? new Date(summary.dataUpdatedAt).toISOString().slice(11, 19) : "—"} UTC</span>}
      />
      <SummaryStrip summary={summary.data} />
      <Card title="Curva de equity" sub="Equity al cierre de cada ciclo (submuestreado)" flush>
        <LineChart
          label="Curva de equity"
          series={series}
          height={200}
          yFormat={(value) => money(value)}
          xFormat={xFormat}
          reference={bankroll ? { y: bankroll, label: `bankroll ${money(bankroll)}` } : undefined}
          empty="El motor aún no ha registrado ciclos en este modo."
        />
      </Card>

      <div className="section-bar">
        <div className="section-title">
          <h2>Eventos</h2>
          <span className="muted">
            {events.data ? `${events.data.events.length} eventos · ${events.data.cities} ciudades` : "cargando…"}
          </span>
          {statusCounts.map(([status, count]) => (
            <span key={status} className="status-count">
              {eventStatusLabel(status)} <strong className="mono">{count}</strong>
            </span>
          ))}
          <span
            className="status-count"
            title={`El motor solo abre posiciones si la cola abierta es ≤ ${pct(threshold)}`}
          >
            Anclados <strong className="mono">{anchoredCount}</strong>
            <span className="muted">(cola ≤ {pct(threshold, 0)})</span>
          </span>
        </div>
        <div className="filters">
          <input
            className="input"
            type="search"
            placeholder="Buscar ciudad o ICAO"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          <Toggle checked={onlyHeld} onChange={setOnlyHeld} label="Solo con posición" />
          <Toggle checked={onlyAnchored} onChange={setOnlyAnchored} label="Solo anclados" />
          <Toggle checked={hideClosed} onChange={setHideClosed} label="Ocultar cerrados" />
        </div>
      </div>
      {events.isError ? (
        <ErrorPanel message={events.error.message} onRetry={() => void events.refetch()} />
      ) : events.isPending ? (
        <LoadingPage cards={2} />
      ) : cities.length ? (
        <div className="ladder-grid">
          {cities.map(([city, list]) => (
            <CityCard key={city} city={city} events={list} threshold={threshold} />
          ))}
        </div>
      ) : (
        <Card>
          <Empty
            title="No hay eventos que mostrar"
            copy={
              events.data.events.length
                ? "Ningún evento coincide con los filtros."
                : "El motor todavía no ha publicado estado de eventos."
            }
          />
        </Card>
      )}
    </>
  );
}
