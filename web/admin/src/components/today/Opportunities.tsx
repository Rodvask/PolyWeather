import type { EngineEvent } from "@/api/types";
import { Card, Empty, Pill, SideTag } from "@/components/ui";
import { cents, pct, prob, shares } from "@/lib/format";
import { NEAR_EDGE, OPPORTUNITY_LIMIT, isTradable, opportunities, shortBracketLabel } from "./model";

/** Open brackets of anchored events where the model has, or nearly has, an edge on the ask. */
export function Opportunities({
  events,
  gapThreshold,
  maxOpenTail,
  onSelect,
  compact = false,
}: {
  events: EngineEvent[];
  gapThreshold: number;
  maxOpenTail: number;
  onSelect: (eventId: string) => void;
  /** Narrow card in Today's side column: city and bracket share a cell and the best five show. */
  compact?: boolean;
}) {
  const rows = opportunities(events, gapThreshold);
  const shown = compact ? rows.slice(0, 5) : rows;
  const tradable = events.filter(isTradable).length;
  return (
    <Card
      title="Opportunities"
      sub={
        compact
          ? "Anchored brackets ranked by edge"
          : `Edge = conservative p − ask − fee (1% · p(1−p)) per share; anchored events only; best ${OPPORTUNITY_LIMIT} with edge ≥ ${Math.round(NEAR_EDGE * 100)} pts`
      }
      flush
    >
      {!tradable ? (
        <Empty
          title="Nothing anchored right now"
          copy={
            compact
              ? `Events anchor once the open tail is ≤ ${pct(maxOpenTail, 0)}.`
              : `The engine trades only once the open tail is ≤ ${pct(maxOpenTail, 0)}; events anchor later in their local day.`
          }
        />
      ) : !rows.length ? (
        <Empty title="No edge" copy={`${tradable} anchored events, but no open bracket is within ${Math.round(-NEAR_EDGE * 100)} points of an edge.`} />
      ) : (
        <div className="table-wrap">
          <table className={`data opp-table${compact ? " opp-table-compact" : ""}`}>
            <thead>
              {compact ? (
                <tr>
                  <th className="opp-market">City · bracket</th>
                  <th className="opp-side">Side</th>
                  <th className="num opp-p" title="Model probability of the side (conservative lower bound)">
                    Model
                  </th>
                  <th className="num opp-ask" title="Best ask for the side">
                    Ask
                  </th>
                  <th className="num opp-edge" title="lcb − ask − fee, per share">
                    Edge
                  </th>
                </tr>
              ) : (
                <tr>
                  <th className="opp-city">City</th>
                  <th className="opp-local">Local</th>
                  <th className="opp-bracket">Bracket</th>
                  <th className="opp-side">Side</th>
                  <th className="num opp-p" title="Model probability of the side (conservative lower bound)">
                    Model p (lcb)
                  </th>
                  <th className="num opp-ask" title="Best ask for the side">
                    Ask
                  </th>
                  <th className="num opp-edge" title="lcb − ask − fee, per share">
                    Edge
                  </th>
                  <th className="opp-flags">Flags</th>
                  <th className="num opp-position">Position</th>
                </tr>
              )}
            </thead>
            <tbody>
              {shown.map((row) => (
                <tr
                  key={row.key}
                  className="opp-row"
                  onClick={() => onSelect(row.event.event_id)}
                  tabIndex={0}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") onSelect(row.event.event_id);
                  }}
                >
                  {compact ? (
                    <>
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
                    </>
                  ) : (
                    <>
                      <td className="strong">{row.event.city}</td>
                      <td className="mono muted">{row.event.local_time}</td>
                      <td className="mono">{row.bracket.label}</td>
                      <td>
                        <SideTag side={row.side} />
                      </td>
                      <td className="num mono">
                        {prob(row.p)} <span className="muted">({prob(row.lcb)})</span>
                      </td>
                      <td className="num mono">{cents(row.ask)}</td>
                      <td className={`num mono strong ${row.edge > 0 ? "up" : "warn-text"}`}>
                        {row.edge > 0 ? "+" : ""}
                        {(row.edge * 100).toFixed(1)}
                      </td>
                      <td>
                        {row.disagrees ? (
                          <Pill tone="warning" title="Model and market differ by at least the disagreement gap">
                            Disagree
                          </Pill>
                        ) : null}
                      </td>
                      <td className="num mono">
                        {row.position ? (
                          <>
                            <SideTag side={row.position.side} /> {shares(row.position.shares)}
                          </>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
