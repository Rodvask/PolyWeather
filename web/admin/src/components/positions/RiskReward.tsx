import type { Positions } from "@/api/types";
import { Kpi, KpiStrip, Pnl } from "@/components/ui";
import { isNum, money, num, pct, pnlClass, signedMoney } from "@/lib/format";

/** Win rate needed to break even when the average win and loss stay as they are. */
function breakEven(avgWin: number | null, avgLoss: number | null): number | null {
  return isNum(avgWin) && isNum(avgLoss) && avgWin + avgLoss > 0 ? avgLoss / (avgWin + avgLoss) : null;
}

export function PositionsKpis({ data, atRisk }: { data: Positions; atRisk: number }) {
  const { totals } = data;
  const { risk } = totals;
  const unmarked = data.open.filter((row) => row.mark_value === null).length;
  const maxPayout = data.open.reduce((sum, row) => sum + row.shares, 0);
  const winsPerLoss = isNum(risk.avg_win) && isNum(risk.avg_loss) && risk.avg_win > 0 ? risk.avg_loss / risk.avg_win : null;
  const needed = breakEven(risk.avg_win, risk.avg_loss);
  return (
    <KpiStrip>
      <Kpi
        label="Open"
        value={totals.open_count}
        tone={atRisk ? "alert" : undefined}
        sub={atRisk ? `${atRisk} at risk` : "none at risk"}
      />
      <Kpi label="At cost" value={money(totals.open_cost)} sub={`max payout ${money(maxPayout)}`} />
      <Kpi
        label="Marked value"
        value={money(totals.mark_value)}
        sub={unmarked ? `${unmarked} unmarked` : "at best bid"}
      />
      <Kpi
        label="Unrealized"
        value={signedMoney(totals.unrealized_pnl)}
        tone={pnlClass(totals.unrealized_pnl)}
        sub={totals.open_cost ? `${pct(totals.unrealized_pnl / totals.open_cost)} of cost` : undefined}
      />
      <Kpi
        label="Realized"
        value={signedMoney(totals.realized_pnl)}
        tone={pnlClass(totals.realized_pnl)}
        sub={`${totals.closed_count} closed or settled`}
      />
      <Kpi
        label="Win rate"
        value={pct(risk.win_rate, 0)}
        tone={isNum(risk.win_rate) && isNum(needed) && risk.win_rate < needed ? "warn" : undefined}
        sub={`${risk.wins} won · ${risk.losses} lost`}
      />
      <Kpi
        label="Avg win / avg loss"
        value={
          <span className="split-value">
            <Pnl value={risk.avg_win} />
            <span className="muted">/</span>
            <Pnl value={isNum(risk.avg_loss) ? -risk.avg_loss : null} />
          </span>
        }
        sub="per closed position"
      />
      <Kpi
        label="Profit factor"
        value={num(risk.profit_factor, 2)}
        tone={isNum(risk.profit_factor) ? (risk.profit_factor < 1 ? "down" : "up") : undefined}
        sub={`${signedMoney(risk.gross_win)} / ${signedMoney(-risk.gross_loss)}`}
      />
      <Kpi
        label="Wins to cover a loss"
        value={isNum(winsPerLoss) ? `${num(winsPerLoss, 1)}×` : "—"}
        tone={isNum(winsPerLoss) && winsPerLoss > 1 ? "warn" : undefined}
        sub={isNum(needed) ? `break-even win rate ${pct(needed, 0)}` : "needs a win and a loss"}
      />
    </KpiStrip>
  );
}

/**
 * The asymmetry in one line: one average loss against average wins, and the
 * actual win rate against the win rate that would break even.
 */
export function RiskBanner({ data }: { data: Positions }) {
  const { risk } = data.totals;
  const needed = breakEven(risk.avg_win, risk.avg_loss);
  if (!isNum(risk.avg_win) || !isNum(risk.avg_loss) || !isNum(needed) || !isNum(risk.win_rate)) return null;
  const scale = Math.max(risk.avg_win, risk.avg_loss);
  const short = risk.win_rate < needed;
  return (
    <section className={`rr-banner card${short ? " short" : ""}`} aria-label="Risk and reward">
      <div className="rr-copy">
        <strong>
          One average loss erases {num(risk.avg_loss / risk.avg_win, 1)} average wins.
        </strong>
        <span>
          To break even the engine has to win <b>{pct(needed, 0)}</b> of its trades; it has won{" "}
          <b className={short ? "down-text" : "up-text"}>{pct(risk.win_rate, 0)}</b> of {risk.trades}.
        </span>
      </div>
      <div className="rr-bars">
        <div className="rr-row">
          <span className="rr-key">Avg win</span>
          <span className="rr-track">
            <i className="win" style={{ width: `${(risk.avg_win / scale) * 100}%` }} />
          </span>
          <span className="pnl up mono">{signedMoney(risk.avg_win)}</span>
        </div>
        <div className="rr-row">
          <span className="rr-key">Avg loss</span>
          <span className="rr-track">
            <i className="loss" style={{ width: `${(risk.avg_loss / scale) * 100}%` }} />
          </span>
          <span className="pnl down mono">{signedMoney(-risk.avg_loss)}</span>
        </div>
        <div className="rr-row" title="Actual win rate (bar) against the break-even win rate (tick)">
          <span className="rr-key">Win rate</span>
          <span className="rr-track">
            <i className={short ? "loss" : "win"} style={{ width: `${risk.win_rate * 100}%` }} />
            <b className="rr-tick" style={{ left: `${needed * 100}%` }} />
          </span>
          <span className="mono">
            {pct(risk.win_rate, 0)} <span className="muted">/ {pct(needed, 0)}</span>
          </span>
        </div>
      </div>
    </section>
  );
}
