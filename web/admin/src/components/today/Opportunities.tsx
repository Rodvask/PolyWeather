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
        <div className="opp-list">
          {rows.map((row) => (
            <button
              key={row.key}
              type="button"
              className="opp-item"
              onClick={() => onSelect(row.event.event_id)}
              title={`${row.event.city} ${shortBracketLabel(row.bracket.label)} · model ${prob(row.p)} · ask ${cents(row.ask)} · edge ${row.edge > 0 ? "+" : ""}${(row.edge * 100).toFixed(1)}`}
            >
              <span className="opp-main">
                <span className="opp-city">
                  <strong>{row.event.city}</strong>
                  <em>{shortBracketLabel(row.bracket.label)}</em>
                </span>
                <span className="opp-meta">
                  <SideTag side={row.side} />
                  <span className="mono">{prob(row.p)}</span>
                  <span className="opp-meta-sep">@</span>
                  <span className="mono">{cents(row.ask)}</span>
                </span>
              </span>
              <span className={`opp-edge ${row.edge > 0 ? "up" : "warn-text"}`}>
                <b>
                  {row.edge > 0 ? "+" : ""}
                  {(row.edge * 100).toFixed(1)}
                </b>
                <small>edge</small>
              </span>
            </button>
          ))}
        </div>
      )}
    </Card>
  );
}
