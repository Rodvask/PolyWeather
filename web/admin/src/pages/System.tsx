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
      <PageHead title="Sistema" sub="Ciclos del motor, configuración activa y frescura de los datos." />
      <KpiStrip>
        <Kpi label="Ciclos 24 h" value={num(stats.cycles)} sub={`${num(stats.orders)} órdenes`} />
        <Kpi label="Duración media" value={duration(stats.avg_duration_s)} sub={`máx. ${duration(stats.max_duration_s)}`} />
        <Kpi label="Ciclos con error" value={num(stats.error_cycles)} tone={stats.error_cycles ? "warn" : ""} sub="últimas 24 h" />
        <Kpi label="Ciclos detenidos" value={num(stats.halted_cycles)} tone={stats.halted_cycles ? "alert" : ""} sub="últimas 24 h" />
        <Kpi
          label="METAR atrasados"
          value={`${staleMetar}/${metar.length}`}
          tone={staleMetar ? "warn" : ""}
          sub="estaciones con eventos"
        />
        <Kpi
          label="Cuenta"
          value={money(account?.bankroll)}
          sub={account ? `desde ${dt(account.started_at)}` : "sin cuenta registrada"}
        />
      </KpiStrip>

      <Card
        title="Últimos ciclos"
        sub={
          <span className="status-counts">
            Eventos desde ayer:{" "}
            {Object.keys(eventStatus).length
              ? Object.entries(eventStatus).map(([status, count]) => (
                  <span key={status} className="status-count">
                    {eventStatusLabel(status)} <strong className="mono">{count}</strong>
                  </span>
                ))
              : "ninguno"}
          </span>
        }
        flush
      >
        <div className="table-wrap table-scroll short">
          <table className="data">
            <thead>
              <tr>
                <th className="num">#</th>
                <th>Inicio (UTC)</th>
                <th className="num">Duración</th>
                <th className="num">Eventos</th>
                <th className="num">Candidatos</th>
                <th className="num">Órdenes</th>
                <th className="num">Caja</th>
                <th className="num">Exposición</th>
                <th className="num">Equity</th>
                <th>Estado</th>
                <th>Errores</th>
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
                        <Pill tone="critical">Detenido</Pill>
                      ) : cycle.errors.length ? (
                        <Pill tone="warning">Con errores</Pill>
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
                <EmptyRow colSpan={11} title="Sin ciclos" copy="El motor no ha registrado ciclos en este modo." />
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="grid grid-2 section-gap">
        <Card title="Frescura METAR" sub="Última observación por estación con eventos" flush>
          <div className="table-wrap table-scroll short">
            <table className="data">
              <thead>
                <tr>
                  <th>ICAO</th>
                  <th>Ciudad</th>
                  <th>Última obs. (UTC)</th>
                  <th className="num">Edad</th>
                  <th className="num">Temp.</th>
                  <th className="num">Motor</th>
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
                        <Pill tone={row.tone}>{row.age_s === null ? "sin datos" : ago(row.age_s)}</Pill>
                      </td>
                      <td className="num">{temp(row.temp_c, "C")}</td>
                      <td className="num muted">{shortDt(row.engine_obs_at)}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow colSpan={6} title="Sin estaciones" copy="No hay eventos en engine_event_state." />
                )}
              </tbody>
            </table>
          </div>
        </Card>

        <Card title="Salud de datos" sub="Tabla data_health" flush>
          <div className="table-wrap table-scroll short">
            <table className="data">
              <thead>
                <tr>
                  <th>Fuente</th>
                  <th>Estado</th>
                  <th>Último dato (UTC)</th>
                  <th className="num">Edad</th>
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
                  <EmptyRow colSpan={5} title="Sin filas en data_health" />
                )}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <Card
        title="Configuración activa"
        sub={query.data.config_cycle_id ? `Ciclo #${query.data.config_cycle_id} · ${dt(query.data.config_at)} UTC` : undefined}
        className="section-gap"
      >
        {config ? <pre className="json">{JSON.stringify(config, null, 2)}</pre> : <Empty title="Sin configuración registrada" />}
      </Card>
    </>
  );
}
