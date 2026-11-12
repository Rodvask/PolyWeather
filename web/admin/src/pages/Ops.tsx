import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { SchedulerRow } from "@/api/types";
import {
  EmptyRow,
  ErrorPanel,
  LoadingPage,
  Metric,
  PageHead,
  Pill,
  StatusIcon,
} from "@/components/ui";
import { dt, duration, num } from "@/lib/format";

function SchedulerTable({ schedulers }: { schedulers: Record<string, SchedulerRow> }) {
  const rows = Object.entries(schedulers);
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Scheduler</th>
            <th>Status</th>
            <th>Last heartbeat</th>
            <th>Updated</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <EmptyRow
              colSpan={4}
              title="No scheduler heartbeats"
              copy="Install the timers and run one cycle per scheduler."
            />
          ) : (
            rows.map(([name, row]) => (
              <tr key={name}>
                <td className="strong">{name}</td>
                <td>
                  <Pill tone={row.status === "ok" ? "ok" : "warning"} label={row.status} />
                </td>
                <td className="mono nowrap">{dt(row.last_ts)}</td>
                <td className="mono nowrap muted">{dt(row.updated_at)}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

export function OpsPage() {
  const query = useQuery({
    queryKey: queryKeys.ops,
    queryFn: api.ops,
    refetchInterval: 30_000,
  });
  const meta = useQuery({
    queryKey: queryKeys.meta,
    queryFn: api.meta,
    staleTime: 300_000,
  });

  if (query.isPending) return <LoadingPage cards={4} />;
  if (query.isError) {
    return <ErrorPanel message={query.error.message} onRetry={() => query.refetch()} />;
  }

  const data = query.data;
  const drift = data.drift;
  const nowcast = data.nowcasts[0];
  const champion = data.champions[0];
  const warnings = data.checks.filter((check) => check.state !== "ok").length;
  const metaValue = meta.data;

  return (
    <>
      <PageHead
        eyebrow="Autonomy readiness"
        title="Automation status"
        description="What runs unattended, what is deliberately human-gated, and where the next failure would surface."
        right={
          <>
            <Pill tone="info" label="paper only" />
            <span>{dt(new Date().toISOString())}</span>
          </>
        }
      />

      <section className="kpi-grid" aria-label="Readiness metrics">
        <Metric
          label="Readiness checks"
          value={`${data.checks.length - warnings} / ${data.checks.length}`}
          hint="passing"
          tone={warnings === 0 ? "ok" : "warning"}
        />
        <Metric
          label="Scheduler heartbeats"
          value={num(Object.keys(data.schedulers).length)}
          hint="shadow · nowcast · challenger"
        />
        <Metric
          label="Nowcast age"
          value={duration(data.nowcast_age)}
          hint="7-day target"
          tone={data.nowcast_age === null || data.nowcast_age > 604_800 ? "warning" : "ok"}
        />
        <Metric
          label="Model artifact age"
          value={duration(data.refresh_age)}
          hint="36-hour refresh target"
          tone={data.refresh_age === null || data.refresh_age > 129_600 ? "warning" : "ok"}
        />
      </section>

      <div className="grid grid-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Readiness checks</h2>
              <p className="card-sub">Static and data-derived gates</p>
            </div>
            <Pill tone={warnings ? "warning" : "ok"} label={warnings ? `${warnings} attention` : "all clear"} />
          </div>
          <div className="card-body">
            <div className="status-list">
              {data.checks.map((check) => (
                <div className="status-item" key={check.label}>
                  <div className={`status-icon ${check.state}`}>
                    <StatusIcon tone={check.state} />
                  </div>
                  <div className="status-copy">
                    <strong>{check.label}</strong>
                    <span>{check.detail}</span>
                  </div>
                  <div className="status-trailing">
                    <Pill tone={check.state} label={check.state} />
                  </div>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Scheduler heartbeats</h2>
              <p className="card-sub">Written by systemd timers</p>
            </div>
          </div>
          <SchedulerTable schedulers={data.schedulers} />
          <div className="card-footer">
            <span className="muted-2 tiny">Health rows are written only after a cycle completes.</span>
          </div>
        </section>
      </div>

      <section className="card section-gap">
        <div className="card-header">
          <div>
            <h2 className="card-title">Residual drift</h2>
            <p className="card-sub">
              Latest persisted snapshot · risk multipliers are consumed only by manual preflight
            </p>
          </div>
          {drift ? <Pill tone={drift.complete ? "ok" : "warning"} label={drift.complete ? "complete" : "filtered"} /> : null}
        </div>
        {drift ? (
          <div className="card-body">
            <div className="fact-grid">
              <div className="fact">
                <span>Window</span>
                <strong className="mono">
                  {drift.start_date} → {drift.end_date}
                </strong>
              </div>
              <div className="fact">
                <span>Generated</span>
                <strong className="mono">{dt(drift.generated_at)}</strong>
              </div>
              <div className="fact">
                <span>Scopes</span>
                <strong>{drift.summary.scopes ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>OK</span>
                <strong className="positive">{drift.summary.ok ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>Warning</span>
                <strong className="warning-text">{drift.summary.warning ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>Drift</span>
                <strong className="negative">{drift.summary.drift ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>Insufficient</span>
                <strong>{drift.summary.insufficient ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>Min multiplier</span>
                <strong>{drift.summary.min_risk_multiplier ?? "—"}</strong>
              </div>
            </div>
          </div>
        ) : (
          <div className="empty">
            <strong>No drift snapshot persisted</strong>
            <span>Run the daily drift job. Until then, manual preflight can operate without a multiplier; autonomous sizing must not.</span>
          </div>
        )}
      </section>

      <div className="grid grid-2 section-gap">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Artifacts in production</h2>
              <p className="card-sub">What inference and shadow evaluation will load next</p>
            </div>
          </div>
          <div className="card-body">
            <div className="fact-grid">
              <div className="fact">
                <span>Champion</span>
                <strong className="mono">{champion?.model_version ?? "none"}</strong>
              </div>
              <div className="fact">
                <span>Nowcast</span>
                <strong className="mono">{nowcast?.model_version ?? "none"}</strong>
              </div>
              <div className="fact">
                <span>Nowcast built</span>
                <strong className="mono">{nowcast ? dt(nowcast.created_at) : "—"}</strong>
              </div>
              <div className="fact">
                <span>Latest model write</span>
                <strong className="mono">{dt(data.latest.model)}</strong>
              </div>
              <div className="fact">
                <span>Latest prediction</span>
                <strong className="mono">{dt(data.latest.prediction)}</strong>
              </div>
              <div className="fact">
                <span>Latest decision</span>
                <strong className="mono">{dt(data.latest.decision)}</strong>
              </div>
            </div>
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Runtime</h2>
              <p className="card-sub">Non-secret process facts</p>
            </div>
          </div>
          <div className="card-body">
            <div className="fact-grid">
              <div className="fact">
                <span>Version</span>
                <strong>{metaValue?.version ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>Mode</span>
                <strong>{metaValue?.mode_label ?? "—"}</strong>
              </div>
              <div className="fact">
                <span>Auth</span>
                <strong>{metaValue?.auth_required ? "password" : "anonymous loopback"}</strong>
              </div>
              <div className="fact">
                <span>Session</span>
                <strong>{metaValue?.session_hours ?? "—"}h</strong>
              </div>
            </div>
            <p className="card-sub" style={{ marginTop: 14 }}>
              The console has no write routes. Model promotion and risk changes require explicit CLI operations
              with audit rows.
            </p>
          </div>
        </section>
      </div>
    </>
  );
}
