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
        title="Positions"
        sub="Open positions marked to the best bid, plus closed and settled history."
        right={
          <input
            className="input"
            type="search"
            placeholder="Filter city or bracket"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        }
      />
      <KpiStrip>
        <Kpi label="Open" value={totals.open_count} />
        <Kpi label="Open cost" value={money(totals.open_cost)} />
        <Kpi label="Mark value" value={money(totals.mark_value)} />
        <Kpi label="Unrealized" value={signedMoney(totals.unrealized_pnl)} tone={pnlClass(totals.unrealized_pnl)} />
        <Kpi label="Closed" value={totals.closed_count} />
        <Kpi label="Realized" value={signedMoney(totals.realized_pnl)} tone={pnlClass(totals.realized_pnl)} />
      </KpiStrip>

      <Card title="Open" sub={`${open.length} positions`} flush>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>City</th>
                <th>Date</th>
                <th>Bracket</th>
                <th>Side</th>
                <th className="num">Shares</th>
                <th className="num">Avg cost</th>
                <th className="num">Cost</th>
                <th className="num">Bid</th>
                <th className="num">Value</th>
                <th className="num">P&amp;L</th>
                <th className="num">%</th>
                <th className="num">Marked</th>
                <th className="num">Age</th>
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
                    <td className="num muted">{row.mark_at ? ago((Date.now() - Date.parse(row.mark_at)) / 1000) : "unmarked"}</td>
                    <td className="num muted">{duration(row.age_s)}</td>
                  </tr>
                ))
              ) : (
                <EmptyRow colSpan={13} title="No open positions" />
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="History" sub={`${history.length} closed or settled (max 500)`} flush className="section-gap">
        <div className="table-wrap table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th>Closed (UTC)</th>
                <th>City</th>
                <th>Date</th>
                <th>Bracket</th>
                <th>Side</th>
                <th>Status</th>
                <th className="num">Entry</th>
                <th className="num">Exit</th>
                <th className="num">Invested</th>
                <th className="num">Fees</th>
                <th className="num">P&amp;L</th>
                <th className="num">ROI</th>
                <th className="num">Held</th>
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
                <EmptyRow colSpan={13} title="No history" copy="No position has been closed or settled yet." />
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
