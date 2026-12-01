import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Decision, OpenPosition, StationPnl } from "@/api/types";
import {
  BarChart,
  DecisionPill,
  EmptyRow,
  ErrorPanel,
  LoadingPage,
  Metric,
  OutcomePill,
  PageHead,
  Pill,
} from "@/components/ui";
import { date, decimal, dt, money, num, pct, pnlTone, truncate } from "@/lib/format";

function PositionRow({ position }: { position: OpenPosition }) {
  return (
    <tr>
      <td>
        <span className="strong">
          {position.station_id} · {position.bracket_label}
        </span>
        <div className="tiny muted">
          {position.side} · {position.statistic}
        </div>
      </td>
      <td className="mono nowrap">{date(position.target_date)}</td>
      <td className="num">{decimal(position.fill_average_price)}</td>
      <td className="num">{money(position.fill_notional)}</td>
      <td className="num positive">{decimal(position.net_edge)}</td>
    </tr>
  );
}

function StationRow({ row }: { row: StationPnl }) {
  return (
    <tr>
      <td className="strong">{row.station_id}</td>
      <td className="num">{num(row.buys)}</td>
      <td className="num">{num(row.settled)}</td>
      <td className="num">{num(row.wins)}</td>
      <td className={`num ${pnlTone(row.pnl)}`}>{money(row.pnl)}</td>
    </tr>
  );
}

function LedgerRow({ decision }: { decision: Decision }) {
  return (
    <tr>
      <td className="mono nowrap tiny">{dt(decision.created_at)}</td>
      <td>
        <DecisionPill value={decision.decision} />
      </td>
      <td>
        <span className="strong">
          {decision.side} · {decision.station_id} · {decision.bracket_label}
        </span>
        <div className="tiny muted">
          {decision.statistic} · {date(decision.target_date)} · {truncate(decision.model_version, 34)}
        </div>
      </td>
      <td className="num">{decimal(decision.probability_lcb)}</td>
      <td className="num">{decimal(decision.best_ask)}</td>
      <td className={`num ${decision.net_edge > 0 ? "positive" : ""}`}>
        {decimal(decision.net_edge)}
      </td>
      <td className="num">{decimal(decision.fill_average_price)}</td>
      <td>
        <OutcomePill value={decision.outcome} />
      </td>
      <td className={`num ${pnlTone(decision.pnl)}`}>
        {decision.pnl === null ? "—" : money(decision.pnl)}
      </td>
    </tr>
  );
}

export function PaperPage() {
  const query = useQuery({
    queryKey: queryKeys.paper,
    queryFn: api.paper,
    refetchInterval: 60_000,
  });

  if (query.isPending) return <LoadingPage cards={4} />;
  if (query.isError) {
    return <ErrorPanel message={query.error.message} onRetry={() => query.refetch()} />;
  }

  const data = query.data;
  const summary = data.summary;

  return (
    <>
      <PageHead
        eyebrow="Shadow execution"
        title="Paper book"
        description="Every autonomous decision, simulated at the observed ask. No order ever reaches a venue."
        right={
          <>
            <Pill tone="info" label="paper fills only" />
            <span>{data.decisions.length} decisions shown</span>
          </>
        }
      />

      <section className="kpi-grid" aria-label="Paper book summary">
        <Metric
          label="Paper buys"
          value={num(summary.buys)}
          hint={`${num(summary.open_buys)} open · ${num(summary.settled_buys)} settled`}
        />
        <Metric
          label="Open notional"
          value={money(summary.open_notional)}
          hint="limit-price cost basis"
          tone={summary.open_buys ? "warning" : ""}
        />
        <Metric
          label="Win rate"
          value={pct(summary.win_rate)}
          hint={`${num(summary.wins)} wins · ${num(summary.losses)} losses`}
          tone={summary.win_rate && summary.win_rate > 0.5 ? "positive" : ""}
        />
        <Metric
          label="Realized P&L"
          value={money(summary.pnl)}
          hint="settled paper buys"
          tone={pnlTone(summary.pnl)}
        />
        <Metric label="Total fees" value={money(summary.fees)} hint="simulated fee model" />
      </section>

      <section className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Daily settled P&amp;L</h2>
            <p className="card-sub">Realized outcome by settlement date</p>
          </div>
          <div className="chart-legend">
            <span className="legend-item">
              <span className="legend-swatch" />
              positive
            </span>
            <span className="legend-item">
              <span className="legend-swatch negative" />
              negative
            </span>
          </div>
        </div>
        <BarChart chart={data.pnl.chart} />
      </section>

      <div className="grid grid-2 section-gap">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Open positions</h2>
              <p className="card-sub">Unsettled paper buys by market</p>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Contract</th>
                  <th>Target</th>
                  <th className="right">Entry</th>
                  <th className="right">Notional</th>
                  <th className="right">Edge</th>
                </tr>
              </thead>
              <tbody>
                {data.open_positions.length === 0 ? (
                  <EmptyRow colSpan={5} title="No open paper positions" copy="The shadow loop has no unresolved buys." />
                ) : (
                  data.open_positions.map((position) => (
                    <PositionRow position={position} key={position.decision_id} />
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">By station</h2>
              <p className="card-sub">Settled paper performance</p>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Station</th>
                  <th className="right">Buys</th>
                  <th className="right">Settled</th>
                  <th className="right">Wins</th>
                  <th className="right">P&amp;L</th>
                </tr>
              </thead>
              <tbody>
                {data.by_station.length === 0 ? (
                  <EmptyRow colSpan={5} title="No paper trades by station" />
                ) : (
                  data.by_station.map((row) => <StationRow row={row} key={row.station_id} />)
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <section className="card section-gap">
        <div className="card-header">
          <div>
            <h2 className="card-title">Decision ledger</h2>
            <p className="card-sub">Model output, edge and simulated fill for every evaluation</p>
          </div>
          <span className="muted-2 tiny">Newest first · {data.decisions.length} rows</span>
        </div>
        <div className="table-wrap table-scroll">
          <table>
            <thead>
              <tr>
                <th>When</th>
                <th>Decision</th>
                <th>Contract</th>
                <th className="right">Model p LCB</th>
                <th className="right">Ask</th>
                <th className="right">Edge</th>
                <th className="right">Fill</th>
                <th>Outcome</th>
                <th className="right">P&amp;L</th>
              </tr>
            </thead>
            <tbody>
              {data.decisions.length === 0 ? (
                <EmptyRow colSpan={9} title="No decisions recorded" copy="Run the shadow loop to populate the ledger." />
              ) : (
                data.decisions.map((decision) => (
                  <LedgerRow decision={decision} key={decision.decision_id} />
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
