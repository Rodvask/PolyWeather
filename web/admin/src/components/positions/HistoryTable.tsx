import { Link } from "react-router-dom";
import type { Position } from "@/api/types";
import { EmptyRow, Pill, Pnl, SideTag } from "@/components/ui";
import { cents, day, duration, hm, money, pnlClass } from "@/lib/format";
import { exitRouteOf, groupRuns, OUTCOME_LABEL, outcomeOf, outcomeTone, routeLabel, utcDay } from "./model";

const COLUMNS = 9;

function DayHead({ dayKey, rows, today }: { dayKey: string; rows: Position[]; today: string }) {
  const pnl = rows.reduce((sum, row) => sum + row.realized_pnl, 0);
  const wins = rows.filter((row) => row.realized_pnl > 0.005).length;
  const losses = rows.filter((row) => row.realized_pnl < -0.005).length;
  return (
    <tr className="day-row">
      <td colSpan={COLUMNS}>
        <div className="day-bar">
          <span className="day-name">
            {dayKey === "—" ? "No close time" : day(dayKey)}
            {dayKey === today ? <span className="muted"> · today</span> : null}
          </span>
          <span className="day-stats">
            <span>
              <b>{rows.length}</b> {rows.length === 1 ? "position" : "positions"}
            </span>
            <span>
              <b className="up-text">{wins}</b>W <b className="down-text">{losses}</b>L
            </span>
            <Pnl value={pnl} />
          </span>
        </div>
      </td>
    </tr>
  );
}

export function HistoryTable({ rows, nowIso }: { rows: Position[]; nowIso: string }) {
  const today = utcDay(nowIso) ?? "";
  const groups = groupRuns(rows, (row) => utcDay(row.closed_at) ?? "—");
  return (
    <div className="table-wrap table-scroll">
      <table className="data stack history-table">
        <thead>
          <tr>
            <th>Closed (UTC)</th>
            <th>Market</th>
            <th>Outcome</th>
            <th>Exit</th>
            <th className="num">Entry → exit</th>
            <th className="num">Invested</th>
            <th className="num">P&amp;L</th>
            <th className="num">ROI</th>
            <th className="num">Held</th>
          </tr>
        </thead>
        {groups.length ? (
          groups.map((group) => (
            <tbody key={group.key}>
              <DayHead dayKey={group.key} rows={group.rows} today={today} />
              {group.rows.map((row) => {
                const outcome = outcomeOf(row);
                const move = row.entry_price !== null && row.exit_price !== null ? row.exit_price - row.entry_price : null;
                return (
                  <tr key={row.token_id} className={`h-row ${outcome}`}>
                    <td className="c-time mono muted">{hm(row.closed_at)}</td>
                    <td className="c-market">
                      <Link className="strong city-link" to={`/orders?city=${encodeURIComponent(row.city)}`}>
                        {row.city}
                      </Link>
                      <span className="muted"> {day(row.target_date)} </span>
                      <SideTag side={row.side} /> <span className="mono">{row.bracket_label}</span>
                    </td>
                    <td className="c-outcome">
                      <Pill tone={outcomeTone(row)}>{OUTCOME_LABEL[outcome]}</Pill>
                    </td>
                    <td className="c-route">
                      <span className={`route route-${exitRouteOf(row) ?? "none"}`}>{routeLabel(exitRouteOf(row))}</span>
                    </td>
                    <td className="c-prices num mono">
                      {cents(row.entry_price)}
                      <span className={`arrow ${pnlClass(move)}`}> → </span>
                      <span className={`pnl ${pnlClass(move)}`}>{cents(row.exit_price)}</span>
                    </td>
                    <td className="c-invested num" data-label="Invested">
                      {money(row.invested)}
                    </td>
                    <td className="c-pnl num">
                      <Pnl value={row.realized_pnl} />
                    </td>
                    <td className="c-roi num" data-label="ROI">
                      <Pnl value={row.roi} kind="pct" />
                    </td>
                    <td className="c-held num muted" data-label="Held">
                      {duration(row.hold_s)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          ))
        ) : (
          <tbody>
            <EmptyRow colSpan={COLUMNS} title="No history" copy="No position matches, or none has closed yet." />
          </tbody>
        )}
      </table>
    </div>
  );
}
