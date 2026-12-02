import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { Decision, HealthItem } from "@/api/types";
import {
  DecisionPill,
  EmptyRow,
  ErrorPanel,
  LineChart,
  LoadingPage,
  Metric,
  PageHead,
  Pill,
  StatusIcon,
} from "@/components/ui";
import { age, date, decimal, dt, money, num, pnlTone } from "@/lib/format";

function HealthRow({ item }: { item: HealthItem }) {
  return (
    <tr>
      <td>
        <span className="strong">{item.source}</span>
        <div className="tiny muted">{item.description}</div>
      </td>
      <td>
        <Pill tone={item.tone} label={item.severity} />
      </td>
      <td className="muted">{item.status}</td>
      <td className="mono nowrap">{dt(item.last_ts)}</td>
      <td className="mono nowrap">{item.age_s === null ? "—" : age(item.last_ts)}</td>
      <td className="muted tiny">{item.issue ?? "—"}</td>
    </tr>
  );
}

function RecentDecisionRow({ decision }: { decision: Decision }) {
  return (
    <tr>
      <td>
        <DecisionPill value={decision.decision} />
      </td>
      <td>
        <span className="strong">
          {decision.side} · {decision.station_id} · {decision.bracket_label}
        </span>
        <div className="tiny muted">
          {decision.statistic} · {date(decision.target_date)}
        </div>
      </td>
      <td className={`num ${decision.net_edge > 0 ? "positive" : ""}`}>
        {decimal(decision.net_edge)}
      </td>
      <td className={`num ${pnlTone(decision.pnl)}`}>
        {decision.pnl === null ? "—" : money(decision.pnl)}
      </td>
    </tr>
  );
}

export function OverviewPage() {
  const query = useQuery({
    queryKey: queryKeys.overview,
    queryFn: api.overview,
    refetchInterval: 30_000,
  });

  if (query.isPending) return <LoadingPage cards={4} />;
  if (query.isError) {
    return <ErrorPanel message={query.error.message} onRetry={() => query.refetch()} />;
  }

  const data = query.data;
  const counts = data.health.counts;
  const systemTone = counts.critical ? "critical" : counts.warning ? "warning" : "ok";
  const pnl = data.paper.pnl;
  const nowcast = data.nowcasts[0];
  const chart = data.activity.quote_chart;

  return (
    <>
      <PageHead
        eyebrow="Operations overview"
        title="System at a glance"
        description="Live health, model activity and paper decisions across the weather market stack."
        right={
          <>
            <Pill
              tone={systemTone}
              label={`${counts.critical} critical · ${counts.warning} warning`}
            />
            <span>{dt(new Date().toISOString())}</span>
          </>
        }
      />

      <section className="kpi-grid" aria-label="Key metrics">
        <Metric
          label="System health"
          value={`${counts.ok} healthy`}
          hint={`${counts.warning} warnings · ${counts.critical} critical`}
          tone={systemTone}
        />
        <Metric
          label="Predictions · 24h"
          value={num(data.predictions_24h)}
          hint="persisted inference runs"
        />
        <Metric
          label="Paper decisions · 24h"
          value={num(data.decisions_24h)}
          hint="shadow fills and no-edge rows"
        />
        <Metric
          label="Open exposure"
          value={money(data.paper.open_notional)}
          hint={`${num(data.paper.open_buys)} open paper buys`}
          tone={data.paper.open_buys ? "warning" : ""}
        />
        <Metric
          label="Realized P&L"
          value={money(pnl)}
          hint={`${num(data.paper.settled_buys)} settled buys`}
          tone={pnlTone(pnl)}
        />
      </section>

      <div className="grid grid-main">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Market data activity</h2>
              <p className="card-sub">Quote and book observations over the last 24 hours</p>
            </div>
            <div className="chart-legend">
              <span className="legend-item">
                <span className="legend-swatch" />
                quotes
              </span>
              <span className="legend-item">
                <span className="legend-swatch secondary" />
                books
              </span>
            </div>
          </div>
          <div className="chart-summary">
            <div>
              <strong>{num(data.activity.quote_total)}</strong>
              <span>quotes</span>
            </div>
            <div>
              <strong>{num(data.activity.book_total)}</strong>
              <span>book snapshots</span>
            </div>
            <div>
              <strong>{age(data.latest.quote)}</strong>
              <span>latest quote</span>
            </div>
          </div>
          <LineChart chart={chart} fillId="activity-fill" label="Hourly quote activity" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Automation status</h2>
              <p className="card-sub">What is learning, what is fixed, what needs a human</p>
            </div>
            <a className="link" href="/ops">
              Review
            </a>
          </div>
          <div className="card-body">
            <div className="status-list">
              <div className="status-item">
                <div className="status-icon">
                  <StatusIcon tone="ok" />
                </div>
                <div className="status-copy">
                  <strong>Paper-only execution</strong>
                  <span>No live order path is enabled.</span>
                </div>
              </div>
              <div className="status-item">
                <div className="status-icon">
                  <StatusIcon tone="ok" />
                </div>
                <div className="status-copy">
                  <strong>Daily baseline + ensemble refresh</strong>
                  <span>
                    Latest artifact {age(data.latest.model)}. Champion routes:{" "}
                    {data.champions.length}.
                  </span>
                </div>
              </div>
              <div className="status-item">
                <div className="status-icon warning">
                  <StatusIcon tone="warning" />
                </div>
                <div className="status-copy">
                  <strong>Primary nowcast is not auto-retrained</strong>
                  <span>
                    {nowcast
                      ? `${nowcast.model_version} · built ${age(nowcast.created_at)}`
                      : "No registered nowcast artifact found."}
                  </span>
                </div>
              </div>
              <div className="status-item">
                <div className="status-icon warning">
                  <StatusIcon tone="warning" />
                </div>
                <div className="status-copy">
                  <strong>Portfolio risk is manual</strong>
                  <span>RiskLimits is wired to preflight, not the autonomous shadow loop.</span>
                </div>
              </div>
            </div>
          </div>
          <div className="card-footer">
            <span className="muted-2 tiny">
              Latest prediction {age(data.latest.prediction)} · latest label {age(data.latest.label)}
            </span>
          </div>
        </section>
      </div>

      <div className="grid grid-2 section-gap">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Latest predictions</h2>
              <p className="card-sub">Most recent persisted model runs</p>
            </div>
            <a className="link" href="/models">
              Models
            </a>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>As of</th>
                  <th>Target</th>
                  <th>Model</th>
                  <th className="right">Brackets</th>
                  <th className="right">Best edge</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_runs.length === 0 ? (
                  <EmptyRow colSpan={5} title="No predictions yet" copy="Run the daily cycle to persist a model run." />
                ) : (
                  data.recent_runs.map((run) => (
                    <tr key={run.run_id}>
                      <td className="mono nowrap">{dt(run.as_of)}</td>
                      <td className="mono nowrap">{date(run.target_date)}</td>
                      <td>
                        <span className="strong">{run.model}</span>
                        <div className="tiny muted ellipsis">{run.model_version}</div>
                      </td>
                      <td className="num">{num(run.brackets)}</td>
                      <td className={`num ${run.best_edge && run.best_edge > 0 ? "positive" : ""}`}>
                        {decimal(run.best_edge)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Recent paper decisions</h2>
              <p className="card-sub">Shadow fills are simulated, never sent</p>
            </div>
            <a className="link" href="/paper">
              Paper book
            </a>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Decision</th>
                  <th>Contract</th>
                  <th className="right">Edge</th>
                  <th className="right">P&amp;L</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_decisions.length === 0 ? (
                  <EmptyRow colSpan={4} title="No paper decisions yet" copy="The first shadow cycle has not selected a trade." />
                ) : (
                  data.recent_decisions.map((decision) => (
                    <RecentDecisionRow decision={decision} key={decision.decision_id} />
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <section className="card section-gap">
        <div className="card-header">
          <div>
            <h2 className="card-title">Data source health</h2>
            <p className="card-sub">Freshness is evaluated against each source threshold</p>
          </div>
          <a className="link" href="/data">
            All sources
          </a>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Source</th>
                <th>Severity</th>
                <th>Status</th>
                <th>Last timestamp</th>
                <th>Age</th>
                <th>Issue</th>
              </tr>
            </thead>
            <tbody>
              {data.health.items.slice(0, 7).map((item) => (
                <HealthRow item={item} key={item.source} />
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
