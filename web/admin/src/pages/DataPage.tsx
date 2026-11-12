import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { HealthItem } from "@/api/types";
import {
  CountPills,
  EmptyRow,
  ErrorPanel,
  LatestWrites,
  LoadingPage,
  PageHead,
  Pill,
} from "@/components/ui";
import { date, dt, duration, num, titleCase } from "@/lib/format";

function SourceRow({ item }: { item: HealthItem }) {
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
      <td className="mono nowrap">{duration(item.age_s)}</td>
      <td className="mono nowrap muted">{duration(item.max_age_s)}</td>
      <td className="muted tiny">{item.issue ?? "—"}</td>
    </tr>
  );
}

export function DataPage() {
  const query = useQuery({
    queryKey: queryKeys.data,
    queryFn: api.data,
    refetchInterval: 30_000,
  });

  if (query.isPending) return <LoadingPage cards={4} />;
  if (query.isError) {
    return <ErrorPanel message={query.error.message} onRetry={() => query.refetch()} />;
  }

  const data = query.data;
  const counts = data.health.counts;
  const tone = counts.critical ? "critical" : counts.warning ? "warning" : "ok";

  return (
    <>
      <PageHead
        eyebrow="Point-in-time data"
        title="Data health"
        description="Freshness against source-specific thresholds. Missing data stays missing; nothing is silently backfilled."
        right={
          <>
            <Pill
              tone={tone}
              label={`${counts.ok} ok · ${counts.warning} warn · ${counts.critical} crit`}
            />
            <span>{dt(new Date().toISOString())}</span>
          </>
        }
      />

      <section className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Source freshness</h2>
            <p className="card-sub">Evaluated at request time against each source threshold</p>
          </div>
          <span className="muted-2 tiny">Thresholds vary by cadence</span>
        </div>
        <CountPills counts={counts} />
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Source</th>
                <th>Severity</th>
                <th>Status</th>
                <th>Last timestamp</th>
                <th>Age</th>
                <th>Max age</th>
                <th>Issue</th>
              </tr>
            </thead>
            <tbody>
              {data.health.items.map((item) => (
                <SourceRow item={item} key={item.source} />
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="grid grid-2 section-gap">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Row coverage</h2>
              <p className="card-sub">Persisted facts by table</p>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Table</th>
                  <th className="right">Rows</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.counts).length === 0 ? (
                  <EmptyRow colSpan={2} title="No row counts available" />
                ) : (
                  Object.entries(data.counts).map(([name, count]) => (
                    <tr key={name}>
                      <td className="strong">{titleCase(name)}</td>
                      <td className="num">{num(count)}</td>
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
              <h2 className="card-title">Latest writes</h2>
              <p className="card-sub">Newest timestamp per pipeline stage</p>
            </div>
          </div>
          <div className="card-body">
            <LatestWrites latest={data.latest} />
          </div>
        </section>
      </div>

      <section className="card section-gap">
        <div className="card-header">
          <div>
            <h2 className="card-title">Label coverage</h2>
            <p className="card-sub">Resolved daily outcomes available for calibration and evaluation</p>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Station</th>
                <th>Statistic</th>
                <th className="right">Labels</th>
                <th>First target</th>
                <th>Last target</th>
                <th>Latest resolve</th>
              </tr>
            </thead>
            <tbody>
              {data.labels.length === 0 ? (
                <EmptyRow
                  colSpan={6}
                  title="No labels yet"
                  copy="Settlement requires an official observation after the target date."
                />
              ) : (
                data.labels.map((row) => (
                  <tr key={`${row.station_id}-${row.statistic}`}>
                    <td className="strong">{row.station_id}</td>
                    <td className="muted">{row.statistic}</td>
                    <td className="num">{num(row.labels)}</td>
                    <td className="mono nowrap">{date(row.first_target)}</td>
                    <td className="mono nowrap">{date(row.last_target)}</td>
                    <td className="mono nowrap">{dt(row.latest_resolve)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
