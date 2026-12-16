import type { EngineEvent } from "@/api/types";
import { Card, Empty, SideTag } from "@/components/ui";
import { cents, pct, prob } from "@/lib/format";
import { NEAR_EDGE, isTradable, opportunities, shortBracketLabel } from "./model";

const SIDE_LIMIT = 5;

/** Anchored open brackets where the model has, or nearly has, an edge on the ask. */
export function Opportunities({
  events,
  gapThreshold,
  maxOpenTail,
  onSelect,
}: {
  events: EngineEvent[];
  gapThreshold: number;
  maxOpenTail: number;
  onSelect: (eventId: string) => void;
}) {
  const rows = opportunities(events, gapThreshold).slice(0, SIDE_LIMIT);
  const tradable = events.filter(isTradable).length;
  return (
    <Card title="Opportunities" sub="Anchored brackets ranked by edge" flush>
      {!tradable ? (
        <Empty
          title="Nothing anchored right now"
          copy={`Events anchor once the open tail is ≤ ${pct(maxOpenTail, 0)} in their local day.`}
        />
      ) : !rows.length ? (
        <Empty title="No edge" copy={`${tradable} anchored events, but no open bracket is within ${Math.round(-NEAR_EDGE * 100)} points of an edge.`} />
      ) : (
        <div className="table-wrap">
          <table className="data opp-table">
            <thead>
              <tr>
                <th className="opp-market">City · bracket</th>
                <th className="opp-side">Side</th>
                <th className="num opp-p" title="Model probability of the side (point estimate)">
                  Model
                </th>
                <th className="num opp-ask" title="Best ask for the side">
                  Ask
                </th>
                <th className="num opp-edge" title="lcb − ask − fee, per share">
                  Edge
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.key}
                  className="opp-row"
                  onClick={() => onSelect(row.event.event_id)}
                  tabIndex={0}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") onSelect(row.event.event_id);
                  }}
                >
                  <td className="opp-market">
                    <span className="strong">{row.event.city}</span>{" "}
                    <span className="mono muted">{shortBracketLabel(row.bracket.label)}</span>
                  </td>
                  <td>
                    <SideTag side={row.side} />
                  </td>
                  <td className="num mono">{prob(row.p)}</td>
                  <td className="num mono">{cents(row.ask)}</td>
                  <td className={`num mono strong ${row.edge > 0 ? "up" : "warn-text"}`}>
                    {row.edge > 0 ? "+" : ""}
                    {(row.edge * 100).toFixed(1)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
