import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { GroupStats } from "@/api/types";
import { BarChart, curveSeries, LineChart, timeAxisFormat } from "@/components/charts";
import { Card, EmptyRow, ErrorPanel, Kpi, KpiStrip, LoadingPage, PageHead, Pnl, SideTag } from "@/components/ui";
import { day, duration, money, num, pct, pnlClass, signedMoney, signedPct } from "@/lib/format";
import { useMode } from "@/lib/mode";

function GroupTable({ title, rows, label }: { title: string; rows: (GroupStats & { name: string })[]; label: string }) {
  return (
    <Card title={title} flush>
      <div className="table-wrap">
        <table className="data compact">
          <thead>
            <tr>
              <th>{label}</th>
              <th className="num">Trades</th>
              <th className="num">W/L</th>
              <th className="num">Win rate</th>
              <th className="num">Invested</th>
              <th className="num">Realized</th>
              <th className="num">ROI</th>
              <th className="num">Avg ROI</th>
              <th className="num">Open</th>
              <th className="num">Unrealized</th>
            </tr>
          </thead>
          <tbody>
            {rows.length ? (
              rows.map((row) => (
                <tr key={row.name}>
                  <td className="strong">{label === "Side" ? <SideTag side={row.name} /> : row.name}</td>
                  <td className="num">{row.trades}</td>
                  <td className="num muted">
                    {row.wins}/{row.losses}
                  </td>
                  <td className="num">{pct(row.win_rate)}</td>
                  <td className="num">{money(row.invested)}</td>
                  <td className="num">
                    <Pnl value={row.realized_pnl} />
                  </td>
                  <td className="num">
                    <Pnl value={row.roi} kind="pct" />
                  </td>
                  <td className="num">
                    <Pnl value={row.avg_roi} kind="pct" />
                  </td>
                  <td className="num">{row.open}</td>
                  <td className="num">
                    <Pnl value={row.open ? row.unrealized_pnl : null} />
                  </td>
                </tr>
              ))
            ) : (
              <EmptyRow colSpan={10} title="No trades" />
            )}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export function PerformancePage() {
  const mode = useMode();
  const query = useQuery({
    queryKey: queryKeys.performance(mode),
    queryFn: () => api.performance(mode),
    refetchInterval: 60_000,
  });

  const charts = useMemo(() => {
    const curve = query.data?.curve ?? [];
    const equity = curveSeries(curve);
    const drawdown = curve.flatMap((point) =>
      point.drawdown_pct === null ? [] : [{ x: Date.parse(point.at), y: point.drawdown_pct }],
    );
    const bars = (query.data?.daily ?? []).flatMap((row) =>
      row.pnl === null
        ? []
        : [
            {
              key: row.day,
              label: day(row.day),
              value: row.pnl,
              detail: `realized ${signedMoney(row.realized_pnl)} · ${row.trades} closes`,
            },
          ],
    );
    return {
      equity: [{ label: "Equity", points: equity, tone: "accent" as const, area: true }],
      drawdown: [{ label: "Drawdown", points: drawdown, tone: "down" as const, area: true }],
      xFormat: timeAxisFormat(equity),
      bars,
    };
  }, [query.data]);

  if (query.isPending) return <LoadingPage cards={3} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const { totals, account, daily, by_city: byCity, by_side: bySide } = query.data;
  const bankroll = account?.bankroll ?? null;

  return (
    <>
      <PageHead title="Performance" sub="Equity, drawdown and P&L by day, city and side. A trade is a closed or settled position." />
      <KpiStrip>
        <Kpi
          label="Equity (last cycle)"
          value={money(totals.equity)}
          sub={<Pnl value={totals.total_return} kind="pct" />}
        />
        <Kpi label="Realized" value={signedMoney(totals.realized_pnl)} tone={pnlClass(totals.realized_pnl)} sub={`fees ${money(totals.fees)}`} />
        <Kpi label="Trades" value={num(totals.trades)} sub={`${totals.wins} won · ${totals.losses} lost`} />
        <Kpi label="Win rate" value={pct(totals.win_rate)} sub={`profit factor ${totals.profit_factor === null ? "—" : totals.profit_factor.toFixed(2)}`} />
        <Kpi label="Avg ROI / trade" value={signedPct(totals.avg_roi)} tone={pnlClass(totals.avg_roi)} sub={`aggregate ROI ${signedPct(totals.roi)}`} />
        <Kpi
          label="Best / worst"
          value={
            <span className="split-value">
              <Pnl value={totals.best} /> <Pnl value={totals.worst} />
            </span>
          }
          sub={`avg hold ${duration(totals.avg_hold_s)}`}
        />
        <Kpi
          label="Max drawdown"
          value={signedPct(totals.max_drawdown_pct)}
          tone={totals.max_drawdown ? "down" : ""}
          sub={signedMoney(totals.max_drawdown)}
        />
        <Kpi label="Open" value={totals.open} sub={<>unrealized <Pnl value={totals.unrealized_pnl} /></>} />
      </KpiStrip>

      <div className="grid grid-2-1">
        <Card title="Equity" sub="End of each cycle, downsampled" flush>
          <LineChart
            label="Equity curve"
            series={charts.equity}
            height={220}
            yFormat={(value) => money(value)}
            xFormat={charts.xFormat}
            reference={bankroll ? { y: bankroll, label: `bankroll ${money(bankroll)}` } : undefined}
            empty="No cycles recorded in this mode."
          />
          <LineChart
            label="Drawdown"
            series={charts.drawdown}
            height={110}
            includeZero
            yFormat={(value) => pct(value, 0)}
            xFormat={charts.xFormat}
            empty="No drawdown to show."
          />
        </Card>
        <Card title="Daily P&L" sub="Equity change per UTC day" flush>
          <BarChart label="Daily P&L" bars={charts.bars} height={330} yFormat={(value) => signedMoney(value)} empty="No complete days yet." />
        </Card>
      </div>

      <div className="grid grid-2 section-gap">
        <GroupTable title="By side" label="Side" rows={bySide.map((row) => ({ ...row, name: row.side }))} />
        <Card title="By day" flush>
          <div className="table-wrap table-scroll short">
            <table className="data">
              <thead>
                <tr>
                  <th>Day</th>
                  <th className="num">Equity</th>
                  <th className="num">P&amp;L</th>
                  <th className="num">Realized</th>
                  <th className="num">Closes</th>
                </tr>
              </thead>
              <tbody>
                {daily.length ? (
                  [...daily].reverse().map((row) => (
                    <tr key={row.day}>
                      <td className="mono">{row.day}</td>
                      <td className="num">{money(row.equity)}</td>
                      <td className="num">
                        <Pnl value={row.pnl} />
                      </td>
                      <td className="num">
                        <Pnl value={row.trades ? row.realized_pnl : null} />
                      </td>
                      <td className="num">{row.trades}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow colSpan={5} title="No days recorded" />
                )}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <div className="section-gap">
        <GroupTable title="By city" label="City" rows={byCity.map((row) => ({ ...row, name: row.city }))} />
      </div>
    </>
  );
}
