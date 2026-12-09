import { useMemo } from "react";
import type { EquitySplit, EquitySplitPoint } from "@/api/types";
import { LineChart, timeAxisFormat, type XY } from "@/components/charts";
import { Card } from "@/components/ui";
import { money, pct } from "@/lib/format";

type Key = Exclude<keyof EquitySplitPoint, "at">;

function series(points: EquitySplitPoint[], key: Key): XY[] {
  return points.flatMap((point) => {
    const value = point[key];
    return value === null ? [] : [{ x: Date.parse(point.at), y: value }];
  });
}

const SUB =
  "Realized counts open positions at what was paid (cash + cost basis); marked values them at the best bid " +
  "(cash + marks), which can exaggerate losses in thin books. Drawdown is measured on realized equity.";

/** Realized and marked equity with the bankroll reference, and both drawdowns underneath. */
export function EquitySplitCard({ split, bankroll }: { split: EquitySplit; bankroll: number | null }) {
  const charts = useMemo(() => {
    const realized = series(split.points, "realized");
    return {
      equity: [
        { label: "Realized", points: realized, tone: "accent" as const, area: true },
        { label: "Marked", points: series(split.points, "marked"), tone: "muted" as const },
      ],
      drawdown: [
        { label: "Realized drawdown", points: series(split.points, "drawdown_pct"), tone: "down" as const, area: true },
        { label: "Marked drawdown", points: series(split.points, "marked_drawdown_pct"), tone: "muted" as const },
      ],
      xFormat: timeAxisFormat(realized),
    };
  }, [split]);

  return (
    <Card title="Equity: realized vs marked" sub={SUB} className="equity-split" flush>
      <div className="chart-legend split-legend" aria-hidden>
        <span>
          <i className="legend-line realized" /> Realized <strong>{money(split.realized)}</strong>
        </span>
        <span>
          <i className="legend-line marked" /> Marked <strong>{money(split.marked)}</strong>
        </span>
        {bankroll ? (
          <span>
            <i className="legend-line bankroll" /> Bankroll <strong>{money(bankroll)}</strong>
          </span>
        ) : null}
      </div>
      <LineChart
        label="Realized and marked equity"
        series={charts.equity}
        height={230}
        yFormat={(value) => money(value)}
        xFormat={charts.xFormat}
        reference={bankroll ? { y: bankroll, label: "bankroll" } : undefined}
        empty="No cycles recorded in this mode."
      />
      <div className="split-subhead">
        <span>Drawdown from peak</span>
        <span className="muted">
          realized max <strong className="down-text">{pct(split.max_drawdown_pct, 1)}</strong> · marked max{" "}
          <strong className="marked-text">{pct(split.marked_max_drawdown_pct, 1)}</strong>
        </span>
      </div>
      <LineChart
        label="Realized and marked drawdown"
        series={charts.drawdown}
        height={110}
        includeZero
        yFormat={(value) => pct(value, 0)}
        xFormat={charts.xFormat}
        empty="No drawdown to show."
      />
    </Card>
  );
}
