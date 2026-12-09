import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Tone } from "@/api/types";
import {
  Card,
  Empty,
  EmptyRow,
  ErrorPanel,
  Kpi,
  KpiStrip,
  LoadingPage,
  PageHead,
  Pill,
  eventStatusLabel,
} from "@/components/ui";
import { ago, dt, duration, money, num, shortDt, temp } from "@/lib/format";
import { useMode } from "@/lib/mode";

const HEALTH_TONE: Record<string, Tone> = { ok: "ok", degraded: "warning", error: "critical" };

export function SystemPage() {
  const mode = useMode();
  const query = useQuery({
    queryKey: queryKeys.system(mode),
    queryFn: () => api.system(mode),
    refetchInterval: 30_000,
  });

  if (query.isPending) return <LoadingPage cards={3} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const { cycles, stats_24h: stats, account, config, metar, data_health: health, event_status: eventStatus } = query.data;
  const staleMetar = metar.filter((row) => row.tone !== "ok").length;

  return (
    <>
      <PageHead title="System" sub="Engine cycles, active configuration and data freshness." />
      <KpiStrip>
        <Kpi label="Cycles 24 h" value={num(stats.cycles)} sub={`${num(stats.orders)} orders`} />
        <Kpi label="Avg duration" value={duration(stats.avg_duration_s)} sub={`max ${duration(stats.max_duration_s)}`} />
        <Kpi label="Cycles with errors" value={num(stats.error_cycles)} tone={stats.error_cycles ? "warn" : ""} sub="last 24 h" />
        <Kpi label="Halted cycles" value={num(stats.halted_cycles)} tone={stats.halted_cycles ? "alert" : ""} sub="last 24 h" />
        <Kpi
          label="Stale METAR"
          value={`${staleMetar}/${metar.length}`}
          tone={staleMetar ? "warn" : ""}
          sub="stations with events"
        />
        <Kpi
          label="Account"
          value={money(account?.bankroll)}
          sub={account ? `since ${dt(account.started_at)}` : "no account recorded"}
        />
      </KpiStrip>

      <Card
        title="Recent cycles"
        sub={
          <span className="status-counts">
            Events since yesterday:{" "}
            {Object.keys(eventStatus).length
              ? Object.entries(eventStatus).map(([status, count]) => (
                  <span key={status} className="status-count">
                    {eventStatusLabel(status)} <strong className="mono">{count}</strong>
                  </span>
                ))
              : "none"}
          </span>
        }
        flush
      >
        <div className="table-wrap table-scroll short">
          <table className="data">
            <thead>
              <tr>
                <th className="num">#</th>
                <th>Started (UTC)</th>
                <th className="num">Duration</th>
                <th className="num">Events</th>
                <th className="num">Candidates</th>
                <th className="num">Orders</th>
                <th className="num">Cash</th>
                <th className="num">Exposure</th>
                <th className="num">Equity</th>
                <th>Status</th>
                <th>Errors</th>
              </tr>
            </thead>
            <tbody>
              {cycles.length ? (
                cycles.map((cycle) => (
                  <tr key={cycle.cycle_id}>
                    <td className="num muted">{cycle.cycle_id}</td>
                    <td className="mono">{shortDt(cycle.started_at)}</td>
                    <td className="num">{duration(cycle.duration_s)}</td>
                    <td className="num">{cycle.events}</td>
                    <td className="num">{cycle.candidates}</td>
                    <td className="num">{cycle.orders}</td>
                    <td className="num">{money(cycle.cash)}</td>
                    <td className="num">{money(cycle.exposure)}</td>
                    <td className="num">{money(cycle.equity)}</td>
                    <td>
                      {cycle.halted ? (
                        <Pill tone="critical">Halted</Pill>
                      ) : cycle.errors.length ? (
                        <Pill tone="warning">Errors</Pill>
                      ) : (
                        <Pill tone="ok">OK</Pill>
                      )}
                    </td>
                    <td className="errors">
                      {cycle.errors.map((error, index) => (
                        <div key={index} title={error}>
                          {error}
                        </div>
                      ))}
                    </td>
                  </tr>
                ))
              ) : (
                <EmptyRow colSpan={11} title="No cycles" copy="The engine has not recorded any cycles in this mode." />
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="grid grid-2 section-gap">
        <Card title="METAR freshness" sub="Latest observation per station with events" flush>
          <div className="table-wrap table-scroll short">
            <table className="data">
              <thead>
                <tr>
                  <th>ICAO</th>
                  <th>City</th>
                  <th>Last obs (UTC)</th>
                  <th className="num">Age</th>
                  <th className="num">Temp.</th>
                  <th className="num">Engine</th>
                </tr>
              </thead>
              <tbody>
                {metar.length ? (
                  metar.map((row) => (
                    <tr key={row.icao}>
                      <td className="mono strong">{row.icao}</td>
                      <td>{row.cities}</td>
                      <td className="mono">{shortDt(row.observed_at)}</td>
                      <td className="num">
                        <Pill tone={row.tone}>{row.age_s === null ? "no data" : ago(row.age_s)}</Pill>
                      </td>
                      <td className="num">{temp(row.temp_c, "C")}</td>
                      <td className="num muted">{shortDt(row.engine_obs_at)}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow colSpan={6} title="No stations" copy="No events in engine_event_state." />
                )}
              </tbody>
            </table>
          </div>
        </Card>

        <Card title="Data health" sub="data_health table" flush>
          <div className="table-wrap table-scroll short">
            <table className="data">
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Status</th>
                  <th>Last data (UTC)</th>
                  <th className="num">Age</th>
                  <th className="num">Lag</th>
                </tr>
              </thead>
              <tbody>
                {health.length ? (
                  health.map((row) => (
                    <tr key={row.source}>
                      <td className="mono strong">{row.source}</td>
                      <td>
                        <Pill tone={HEALTH_TONE[row.status] ?? "warning"}>{row.status}</Pill>
                      </td>
                      <td className="mono">{shortDt(row.last_ts)}</td>
                      <td className="num">{ago(row.age_s)}</td>
                      <td className="num muted">{duration(row.lag_s)}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow colSpan={5} title="No rows in data_health" />
                )}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <Card
        title="Active configuration"
        sub={query.data.config_cycle_id ? `Cycle #${query.data.config_cycle_id} · ${dt(query.data.config_at)} UTC` : undefined}
        className="section-gap"
      >
        {config ? <pre className="json">{JSON.stringify(config, null, 2)}</pre> : <Empty title="No configuration recorded" />}
      </Card>
    </>
  );
}
