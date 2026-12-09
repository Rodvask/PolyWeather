import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Position } from "@/api/types";
import {
  Card,
  EmptyRow,
  ErrorPanel,
  Kpi,
  KpiStrip,
  LoadingPage,
  PageHead,
  Pnl,
  PositionStatusPill,
  SideTag,
} from "@/components/ui";
import { ago, cents, day, duration, money, pnlClass, shares, shortDt, signedMoney } from "@/lib/format";
import { useMode } from "@/lib/mode";

function matches(position: Position, needle: string): boolean {
  return !needle || `${position.city} ${position.bracket_label} ${position.event_slug}`.toLowerCase().includes(needle);
}

export function PositionsPage() {
  const mode = useMode();
  const query = useQuery({
    queryKey: queryKeys.positions(mode),
    queryFn: () => api.positions(mode),
    refetchInterval: 30_000,
  });
  const [search, setSearch] = useState("");
  const needle = search.trim().toLowerCase();
  const open = useMemo(() => (query.data?.open ?? []).filter((row) => matches(row, needle)), [query.data, needle]);
  const history = useMemo(
    () => (query.data?.history ?? []).filter((row) => matches(row, needle)),
    [query.data, needle],
  );

  if (query.isPending) return <LoadingPage cards={2} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const { totals } = query.data;

  return (
    <>
      <PageHead
        title="Posiciones"
        sub="Posiciones abiertas marcadas al mejor bid e historial cerrado o liquidado."
        right={
          <input
            className="input"
            type="search"
            placeholder="Filtrar ciudad o rango"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        }
      />
      <KpiStrip>
        <Kpi label="Abiertas" value={totals.open_count} />
        <Kpi label="Coste abierto" value={money(totals.open_cost)} />
        <Kpi label="Valor de marca" value={money(totals.mark_value)} />
        <Kpi label="No realizado" value={signedMoney(totals.unrealized_pnl)} tone={pnlClass(totals.unrealized_pnl)} />
        <Kpi label="Cerradas" value={totals.closed_count} />
        <Kpi label="Realizado" value={signedMoney(totals.realized_pnl)} tone={pnlClass(totals.realized_pnl)} />
      </KpiStrip>

      <Card title="Abiertas" sub={`${open.length} posiciones`} flush>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Ciudad</th>
                <th>Fecha</th>
                <th>Rango</th>
                <th>Lado</th>
                <th className="num">Acciones</th>
                <th className="num">Coste medio</th>
                <th className="num">Coste</th>
                <th className="num">Bid</th>
                <th className="num">Valor</th>
                <th className="num">P&amp;L</th>
                <th className="num">%</th>
                <th className="num">Marca</th>
                <th className="num">Antigüedad</th>
              </tr>
            </thead>
            <tbody>
              {open.length ? (
                open.map((row) => (
                  <tr key={row.token_id}>
                    <td className="strong">{row.city}</td>
                    <td className="mono">{day(row.target_date)}</td>
                    <td className="mono">{row.bracket_label}</td>
                    <td>
                      <SideTag side={row.side} />
                    </td>
                    <td className="num">{shares(row.shares)}</td>
                    <td className="num">{cents(row.avg_cost)}</td>
                    <td className="num">{money(row.cost)}</td>
                    <td className="num">{cents(row.mark_bid)}</td>
                    <td className="num">{money(row.mark_value)}</td>
                    <td className="num">
                      <Pnl value={row.unrealized_pnl} />
                    </td>
                    <td className="num">
                      <Pnl value={row.unrealized_pct} kind="pct" />
                    </td>
                    <td className="num muted">{row.mark_at ? ago((Date.now() - Date.parse(row.mark_at)) / 1000) : "sin marca"}</td>
                    <td className="num muted">{duration(row.age_s)}</td>
                  </tr>
                ))
              ) : (
                <EmptyRow colSpan={13} title="Sin posiciones abiertas" />
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Historial" sub={`${history.length} cerradas o liquidadas (máx. 500)`} flush className="section-gap">
        <div className="table-wrap table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th>Cerrada (UTC)</th>
                <th>Ciudad</th>
                <th>Fecha</th>
                <th>Rango</th>
                <th>Lado</th>
                <th>Estado</th>
                <th className="num">Entrada</th>
                <th className="num">Salida</th>
                <th className="num">Invertido</th>
                <th className="num">Comisiones</th>
                <th className="num">P&amp;L</th>
                <th className="num">ROI</th>
                <th className="num">Duración</th>
              </tr>
            </thead>
            <tbody>
              {history.length ? (
                history.map((row) => (
                  <tr key={row.token_id}>
                    <td className="mono muted">{shortDt(row.closed_at)}</td>
                    <td className="strong">{row.city}</td>
                    <td className="mono">{day(row.target_date)}</td>
                    <td className="mono">{row.bracket_label}</td>
                    <td>
                      <SideTag side={row.side} />
                    </td>
                    <td>
                      <PositionStatusPill status={row.status} />
                    </td>
                    <td className="num">{cents(row.entry_price)}</td>
                    <td className="num">{cents(row.exit_price)}</td>
                    <td className="num">{money(row.invested)}</td>
                    <td className="num muted">{money(row.fees)}</td>
                    <td className="num">
                      <Pnl value={row.realized_pnl} />
                    </td>
                    <td className="num">
                      <Pnl value={row.roi} kind="pct" />
                    </td>
                    <td className="num muted">{duration(row.hold_s)}</td>
                  </tr>
                ))
              ) : (
                <EmptyRow colSpan={13} title="Sin historial" copy="Aún no se ha cerrado ni liquidado ninguna posición." />
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
