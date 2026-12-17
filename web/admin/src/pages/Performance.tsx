import { useMemo, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import type { CalibrationBucket, CalibrationStats, GroupStats, Journal, JournalEntry, JournalOutcome, Mode, Side } from "@/api/types";
import { BarChart, GroupedBarChart } from "@/components/charts";
import { EquitySplitCard } from "@/components/performance/EquitySplitCard";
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
  Pnl,
  ScrollTable,
  Segmented,
  SideTag,
} from "@/components/ui";
import { cents, day, duration, money, num, pct, pnlClass, prob, shares, shortDt, signedMoney, signedPct } from "@/lib/format";
import { useMode } from "@/lib/mode";
import "@/styles/performance.css";

const WIN_RULE =
  "A trade wins when it settled in the money or was sold at a profit; any other close is a loss. " +
  "Open positions are excluded. Trades are bucketed by the model probability of the side bought at the first filled buy.";

const OUTCOMES: JournalOutcome[] = ["win", "loss", "open"];

function bucketLabel(bucket: CalibrationBucket): string {
  return bucket.lo === 0 ? `< ${bucket.hi.toFixed(2)}` : `${bucket.lo.toFixed(2)}–${bucket.hi.toFixed(2)}`;
}

function CalibrationRow({ label, stats, total = false }: { label: string; stats: CalibrationStats; total?: boolean }) {
  return (
    <tr className={total ? "total-row" : undefined}>
      <td className={total ? "strong" : "mono"}>{label}</td>
      <td className="num">{stats.trades}</td>
      <td className="num">{prob(stats.avg_p)}</td>
      <td className="num">
        {stats.trades ? (
          <>
            {pct(stats.win_rate, 0)} <span className="muted">({stats.wins}/{stats.trades})</span>
          </>
        ) : (
          <span className="muted">—</span>
        )}
      </td>
      <td className="num">{cents(stats.avg_entry_price)}</td>
      <td className="num">
        <Pnl value={stats.trades ? stats.realized_pnl : null} />
      </td>
    </tr>
  );
}

function Calibration({ calibration }: { calibration: Journal["calibration"] }) {
  const groups = useMemo(
    () =>
      calibration.buckets.map((bucket) => ({
        key: String(bucket.lo),
        label: bucketLabel(bucket),
        values: [bucket.avg_p, bucket.win_rate, bucket.avg_entry_price],
        detail: bucket.trades ? `${bucket.trades} trades · ${bucket.wins} won` : "no closed trades",
      })),
    [calibration],
  );
  const title = (
    <span className="help" title={WIN_RULE}>
      Own-trade calibration
    </span>
  );
  if (calibration.totals.trades < 1) {
    return (
      <Card title={title} sub="Model probability at entry against realized outcomes">
        <Empty title="No closed trades yet" copy="Calibration needs at least one closed or settled position." />
      </Card>
    );
  }
  return (
    <div className="grid grid-2">
      <Card title={title} sub="Model probability at entry against realized outcomes, per entry-p bucket" flush>
        <GroupedBarChart
          label="Own-trade calibration"
          groups={groups}
          series={[
            { label: "Avg model p", tone: "accent" },
            { label: "Win rate", tone: "up" },
            { label: "Avg entry price", tone: "muted" },
          ]}
          height={210}
          yFormat={(value) => pct(value, 0)}
        />
      </Card>
      <Card title="Calibration by entry p" sub="Closed and settled positions" flush>
        <div className="table-wrap">
          <table className="data compact">
            <thead>
              <tr>
                <th title="Model probability of the side bought, at the first filled buy">Entry p</th>
                <th className="num">Trades</th>
                <th className="num">Avg model p %</th>
                <th className="num" title={WIN_RULE}>
                  <span className="help">Win rate</span>
                </th>
                <th className="num" title="Average fill price of the buys, fees excluded">
                  Avg entry
                </th>
                <th className="num">Realized</th>
              </tr>
            </thead>
            <tbody>
              {calibration.buckets.map((bucket) => (
                <CalibrationRow key={bucket.lo} label={bucketLabel(bucket)} stats={bucket} />
              ))}
              <CalibrationRow label="All" stats={calibration.totals} total />
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

function ExitPill({ entry }: { entry: JournalEntry }) {
  if (entry.exit === "open") return <Pill tone="info">Open</Pill>;
  if (entry.exit === "settled_won") return <Pill tone="ok">Settled · won</Pill>;
  if (entry.exit === "settled_lost") return <Pill tone="critical">Settled · lost</Pill>;
  return (
    <Pill tone={entry.outcome === "win" ? "ok" : "neutral"} title={`Sold by the ${entry.exit_reason ?? "unknown"} rule at ${cents(entry.exit_price)}`}>
      Sold · {entry.exit_reason ?? "—"}
    </Pill>
  );
}

function TradeJournal({ journal }: { journal: Journal }) {
  const [params, setParams] = useSearchParams();
  const city = params.get("city") ?? "";
  const outcome = OUTCOMES.find((value) => value === params.get("outcome"));
  const { facets } = journal;
  const rows = journal.trades.filter(
    (entry) => (!city || entry.city === city) && (!outcome || entry.outcome === outcome),
  );
  const setFilter = (key: string, value: string | undefined) =>
    setParams((current) => {
      const next = new URLSearchParams(current);
      if (value) next.set(key, value);
      else next.delete(key);
      return next;
    });

  return (
    <Card
      title="Trade journal"
      sub={`One row per position with fills, newest first · ${facets.total} in total. Times in UTC.`}
      actions={
        <div className="filters">
          <select
            className="input"
            value={city}
            onChange={(event) => setFilter("city", event.target.value || undefined)}
            aria-label="City"
          >
            <option value="">All cities</option>
            {Object.entries(facets.cities).map(([name, count]) => (
              <option key={name} value={name}>
                {name} ({count})
              </option>
            ))}
          </select>
          <Segmented
            label="Outcome"
            value={outcome ?? "all"}
            onChange={(value) => setFilter("outcome", value === "all" ? undefined : value)}
            options={[
              { value: "all", label: "All" },
              { value: "win", label: `Won (${facets.outcomes.win})` },
              { value: "loss", label: `Lost (${facets.outcomes.loss})` },
              { value: "open", label: `Open (${facets.outcomes.open})` },
            ]}
          />
        </div>
      }
      flush
    >
      <ScrollTable>
        <table className="data compact">
          <thead>
            <tr>
              <th>Opened</th>
              <th>Closed</th>
              <th>City</th>
              <th>Date</th>
              <th>Bracket</th>
              <th>Side</th>
              <th className="num" title="Model probability of the side bought, at the first filled buy (%)">
                Model p
              </th>
              <th className="num" title="Average fill price of the buys, fees excluded">
                Avg entry
              </th>
              <th className="num">Shares</th>
              <th className="num" title="Cash paid for the buys, fees included">
                Invested
              </th>
              <th>Exit</th>
              <th className="num">Realized</th>
              <th className="num">ROI</th>
            </tr>
          </thead>
          <tbody>
            {rows.length ? (
              rows.map((entry) => (
                <tr key={entry.token_id}>
                  <td className="mono muted">{shortDt(entry.opened_at)}</td>
                  <td className="mono muted">{shortDt(entry.closed_at)}</td>
                  <td className="strong">{entry.city}</td>
                  <td className="mono">{day(entry.target_date)}</td>
                  <td className="mono">{entry.bracket_label}</td>
                  <td>
                    <SideTag side={entry.side} />
                  </td>
                  <td className="num">{prob(entry.entry_prob)}</td>
                  <td className="num">{cents(entry.entry_price)}</td>
                  <td className="num">{shares(entry.shares)}</td>
                  <td className="num">{money(entry.invested)}</td>
                  <td>
                    <ExitPill entry={entry} />
                  </td>
                  <td className="num">
                    <Pnl value={entry.outcome === "open" && !entry.realized_pnl ? null : entry.realized_pnl} />
                  </td>
                  <td className="num">
                    <Pnl value={entry.roi} kind="pct" />
                  </td>
                </tr>
              ))
            ) : (
              <EmptyRow
                colSpan={13}
                title="No trades"
                copy={facets.total ? "No trade matches the filters." : "No position in this mode has a fill yet."}
              />
            )}
          </tbody>
        </table>
      </ScrollTable>
    </Card>
  );
}

function JournalSections({ mode }: { mode: Mode }) {
  const query = useQuery({
    queryKey: queryKeys.journal(mode),
    queryFn: () => api.journal(mode),
    refetchInterval: 60_000,
  });
  if (query.isPending) return <LoadingPage cards={1} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  return (
    <>
      <div className="section-gap">
        <Calibration calibration={query.data.calibration} />
      </div>
      <div className="section-gap">
        <TradeJournal journal={query.data} />
      </div>
    </>
  );
}

function GroupTable({ title, rows, label }: { title: string; rows: (GroupStats & { name: string })[]; label: string }) {
  return (
    <Card title={title} flush>
      <div className={`table-wrap${rows.length > 16 ? " table-scroll" : ""}`}>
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
                  <td className="strong">{row.name}</td>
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

function SideTable({ rows }: { rows: (GroupStats & { side: Side })[] }) {
  const metrics: { label: string; render: (row: GroupStats) => ReactNode }[] = [
    { label: "Trades", render: (row) => row.trades },
    { label: "W / L", render: (row) => `${row.wins} / ${row.losses}` },
    { label: "Win rate", render: (row) => pct(row.win_rate) },
    { label: "Invested", render: (row) => money(row.invested) },
    { label: "Realized", render: (row) => <Pnl value={row.realized_pnl} /> },
    { label: "ROI", render: (row) => <Pnl value={row.roi} kind="pct" /> },
    { label: "Avg ROI", render: (row) => <Pnl value={row.avg_roi} kind="pct" /> },
    { label: "Open", render: (row) => row.open },
    { label: "Unrealized", render: (row) => <Pnl value={row.open ? row.unrealized_pnl : null} /> },
  ];
  return (
    <Card title="By side" flush>
      <div className="table-wrap">
        <table className="data compact">
          <thead>
            <tr>
              <th>Metric</th>
              {rows.map((row) => (
                <th key={row.side} className="num">
                  <SideTag side={row.side} />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length ? (
              metrics.map((metric) => (
                <tr key={metric.label}>
                  <td className="muted">{metric.label}</td>
                  {rows.map((row) => (
                    <td key={row.side} className="num">
                      {metric.render(row)}
                    </td>
                  ))}
                </tr>
              ))
            ) : (
              <EmptyRow colSpan={3} title="No trades" />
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

  const bars = useMemo(
    () =>
      (query.data?.daily ?? []).flatMap((row) =>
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
      ),
    [query.data],
  );

  if (query.isPending) return <LoadingPage cards={3} />;
  if (query.isError) return <ErrorPanel message={query.error.message} onRetry={() => void query.refetch()} />;
  const { totals, account, daily, by_city: byCity, by_side: bySide, equity_split: split } = query.data;
  const bankroll = account?.bankroll ?? null;
  const realizedReturn = split.realized !== null && bankroll ? split.realized / bankroll - 1 : null;

  return (
    <>
      <PageHead
        title="Performance"
        sub="Realized and marked equity, drawdown, P&L by day, city and side, own-trade calibration and the trade journal. A trade is a closed or settled position."
      />
      <KpiStrip>
        <Kpi
          label="Realized equity"
          value={money(split.realized)}
          sub={
            <>
              <Pnl value={realizedReturn} kind="pct" /> · marked {money(split.marked)}
            </>
          }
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
          value={signedPct(split.max_drawdown_pct)}
          tone={split.max_drawdown ? "down" : ""}
          sub={`realized ${signedMoney(split.max_drawdown)} · marked ${signedPct(split.marked_max_drawdown_pct)}`}
        />
        <Kpi label="Open" value={totals.open} sub={<>unrealized <Pnl value={totals.unrealized_pnl} /></>} />
      </KpiStrip>

      <div className="grid grid-2-1">
        <EquitySplitCard split={split} bankroll={bankroll} />
        <Card title="Daily P&L" sub="Equity change per UTC day" flush>
          <BarChart label="Daily P&L" bars={bars} height={370} yFormat={(value) => signedMoney(value)} empty="No complete days yet." />
        </Card>
      </div>

      <div className="grid grid-2 section-gap">
        <SideTable rows={bySide} />
        <Card title="By day" flush>
          <ScrollTable short>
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
          </ScrollTable>
        </Card>
      </div>

      <div className="section-gap">
        <GroupTable title="By city" label="City" rows={byCity.map((row) => ({ ...row, name: row.city }))} />
      </div>
      <JournalSections mode={mode} />
    </>
  );
}
