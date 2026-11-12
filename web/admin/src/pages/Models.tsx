import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { ModelVersion } from "@/api/types";
import { EmptyRow, ErrorPanel, LoadingPage, PageHead, Pill } from "@/components/ui";
import { age, date, decimal, dt, duration, pct, truncate } from "@/lib/format";

function formatConfig(value: unknown, fallback = "—"): string {
  if (value === null || value === undefined) return fallback;
  if (typeof value === "string" || typeof value === "number") return String(value);
  return fallback;
}

function ChampionRow({ champion }: { champion: ModelVersion }) {
  return (
    <div className="status-item">
      <div className="status-icon" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="m12 3 2.6 5.3 5.8.8-4.2 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8L3.6 9.1l5.8-.8L12 3Z" />
        </svg>
      </div>
      <div className="status-copy">
        <strong>{champion.model_version}</strong>
        <span>
          {champion.model_family} · lead {formatConfig(champion.config.lead_days)} · cutoff{" "}
          {date(champion.data_cutoff)}
        </span>
        <span className="mono tiny muted-2">{truncate(champion.artifact_sha256, 20)}</span>
      </div>
    </div>
  );
}

export function ModelsPage() {
  const query = useQuery({
    queryKey: queryKeys.models,
    queryFn: api.models,
    refetchInterval: 60_000,
  });

  if (query.isPending) return <LoadingPage cards={4} />;
  if (query.isError) {
    return <ErrorPanel message={query.error.message} onRetry={() => query.refetch()} />;
  }

  const data = query.data;
  const nowcast = data.nowcasts[0];
  const nowcastOld = data.nowcast_age !== null && data.nowcast_age > 7 * 86_400;

  return (
    <>
      <PageHead
        eyebrow="Model operations"
        title="Model registry"
        description="Champions in use, the primary nowcast artifact, and the evidence behind promotions."
        right={
          <Pill
            tone={nowcastOld ? "warning" : "ok"}
            label={data.nowcast_age !== null ? `nowcast ${duration(data.nowcast_age)}` : "no nowcast"}
          />
        }
      />

      <div className="grid grid-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Active champions</h2>
              <p className="card-sub">One selected version per family and lead</p>
            </div>
          </div>
          <div className="card-body">
            {data.champions.length === 0 ? (
              <div className="empty">
                <strong>No champion registered</strong>
                <span>The daily pipeline falls back to the freshly built ensemble bundle. Promotion remains human-gated.</span>
              </div>
            ) : (
              <div className="status-list">
                {data.champions.map((champion) => (
                  <ChampionRow champion={champion} key={champion.model_version} />
                ))}
              </div>
            )}
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Primary nowcast artifact</h2>
              <p className="card-sub">nowcast@15 · the best-evidence model</p>
            </div>
            <Pill tone={nowcastOld ? "warning" : "ok"} label={nowcastOld ? "stale" : "current"} />
          </div>
          <div className="card-body">
            {nowcast ? (
              <>
                <div className="fact-grid">
                  <div className="fact">
                    <span>Version</span>
                    <strong>{nowcast.model_version}</strong>
                  </div>
                  <div className="fact">
                    <span>Built</span>
                    <strong>{dt(nowcast.created_at)}</strong>
                  </div>
                  <div className="fact">
                    <span>Data cutoff</span>
                    <strong>{date(nowcast.data_cutoff)}</strong>
                  </div>
                  <div className="fact">
                    <span>Cutoff hour</span>
                    <strong>{formatConfig(nowcast.config.cutoff_hour)}:00 local</strong>
                  </div>
                  <div className="fact mono">
                    <span>SHA-256</span>
                    <strong>{truncate(nowcast.artifact_sha256, 28)}</strong>
                  </div>
                  <div className="fact">
                    <span>Status</span>
                    <strong>{nowcast.status}</strong>
                  </div>
                </div>
                <p className="card-sub" style={{ marginTop: 14 }}>
                  This artifact is <strong>not rebuilt by cron</strong>. It only changes when someone runs and
                  registers a new nowcast build; the intraday scheduler consumes the latest registered version.
                </p>
              </>
            ) : (
              <div className="empty">
                <strong>No nowcast artifact</strong>
                <span>The intraday scheduler will not persist primary predictions until one is registered.</span>
              </div>
            )}
          </div>
        </section>
      </div>

      <section className="card section-gap">
        <div className="card-header">
          <div>
            <h2 className="card-title">Prediction mix · last 7 days</h2>
            <p className="card-sub">Which model versions are actually writing runs</p>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Model</th>
                <th>Version</th>
                <th className="right">Runs</th>
                <th>Last run</th>
                <th>Target range</th>
              </tr>
            </thead>
            <tbody>
              {data.mix.length === 0 ? (
                <EmptyRow
                  colSpan={5}
                  title="No prediction runs in the last 7 days"
                  copy="The daily scheduler or nowcast scheduler has not persisted a run."
                />
              ) : (
                data.mix.map((row) => (
                  <tr key={`${row.model}-${row.model_version}`}>
                    <td className="strong">{row.model}</td>
                    <td className="mono tiny ellipsis">{row.model_version}</td>
                    <td className="num">{row.runs}</td>
                    <td className="mono nowrap">{dt(row.last_run)}</td>
                    <td className="mono nowrap muted">
                      {date(row.first_target)} → {date(row.last_target)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <div className="grid grid-2 section-gap">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Registry activity</h2>
              <p className="card-sub">Newest registered artifacts</p>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Family</th>
                  <th>Lead</th>
                  <th>Cutoff</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {data.versions.length === 0 ? (
                  <EmptyRow colSpan={5} title="Registry is empty" />
                ) : (
                  data.versions.map((version) => (
                    <tr key={version.model_version}>
                      <td className="mono tiny ellipsis">{version.model_version}</td>
                      <td className="muted tiny">{version.model_family}</td>
                      <td className="num">{version.lead_days ?? "—"}</td>
                      <td className="mono nowrap">{date(version.data_cutoff)}</td>
                      <td>
                        <Pill tone={version.status === "champion" ? "ok" : "neutral"} label={version.status} />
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
              <h2 className="card-title">Promotion audit</h2>
              <p className="card-sub">Human-approved champion changes</p>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Version</th>
                  <th>Previous</th>
                  <th>When</th>
                </tr>
              </thead>
              <tbody>
                {data.promotions.length === 0 ? (
                  <EmptyRow
                    colSpan={4}
                    title="No promotions recorded"
                    copy="Promotion and rollback are explicit, audited commands."
                  />
                ) : (
                  data.promotions.map((promotion) => (
                    <tr key={promotion.promotion_id}>
                      <td>
                        <Pill
                          tone={promotion.action === "promote" ? "ok" : "warning"}
                          label={promotion.action}
                        />
                      </td>
                      <td className="mono tiny ellipsis">{promotion.model_version}</td>
                      <td className="mono tiny ellipsis">{promotion.previous_version ?? "—"}</td>
                      <td className="mono nowrap">{dt(promotion.created_at)}</td>
                    </tr>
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
            <h2 className="card-title">Challenger evaluations</h2>
            <p className="card-sub">Settled scores and promotion recommendations</p>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Version</th>
                <th>Window</th>
                <th className="right">Ladders</th>
                <th className="right">Brier</th>
                <th className="right">Log loss</th>
                <th className="right">Top-1</th>
                <th>Recommendation</th>
              </tr>
            </thead>
            <tbody>
              {data.evaluations.length === 0 ? (
                <EmptyRow
                  colSpan={7}
                  title="No evaluations recorded"
                  copy="Weekly challenger scoring writes here when settled evidence exists."
                />
              ) : (
                data.evaluations.map((evaluation) => (
                  <tr key={evaluation.evaluation_id}>
                    <td className="mono tiny ellipsis">{evaluation.model_version}</td>
                    <td className="mono nowrap">
                      {date(evaluation.window_start)} → {date(evaluation.window_end)}
                    </td>
                    <td className="num">{evaluation.n_ladders}</td>
                    <td className="num strong">{decimal(evaluation.brier)}</td>
                    <td className="num">{decimal(evaluation.logloss)}</td>
                    <td className="num">{pct(evaluation.top1)}</td>
                    <td>
                      <Pill
                        tone={evaluation.promote ? "ok" : "neutral"}
                        label={evaluation.promote ? "promote" : "hold"}
                      />
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
      <div className="muted-2 tiny section-gap">Latest artifact write {age(data.nowcasts[0]?.created_at)}.</div>
    </>
  );
}
