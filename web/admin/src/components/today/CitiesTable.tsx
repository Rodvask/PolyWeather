import type { EngineEvent, TodayEventExtra } from "@/api/types";
import { localClock } from "@/components/today/Clock";
import { shortBracketLabel } from "@/components/today/model";
import { EventStatusPill, Pill, SideTag } from "@/components/ui";
import { ago, day, money, pnlClass, signedMoney, temp } from "@/lib/format";
import { useNow } from "@/lib/live";

/** Directory of all events visible in Today's All cities view; a row opens its Focus ladder. */
export function CitiesTable({
  events,
  extras,
  gapThreshold,
  onSelect,
}: {
  events: EngineEvent[];
  extras: Record<string, TodayEventExtra> | undefined;
  gapThreshold: number;
  onSelect: (event: EngineEvent) => void;
}) {
  const now = useNow(30_000);
  return (
    <div className="table-wrap">
      <table className="data compact cities-table">
        <thead>
          <tr>
            <th>City</th>
            <th>Local</th>
            <th>Status</th>
            <th className="num">High / now</th>
            <th className="num">Open tail</th>
            <th className="num">Obs</th>
            <th>Position</th>
            <th className="num">Exposure</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {events.map((event) => {
            const extra = extras?.[event.event_id];
            const clock = extra?.timezone ? localClock(now, extra.timezone) : null;
            const held = event.brackets.flatMap((bracket) =>
              bracket.positions.map((position) => ({ bracket, position })),
            );
            return (
              <tr
                key={event.event_id}
                className="cities-row"
                tabIndex={0}
                aria-label={`Open ${event.city} ladder`}
                onClick={() => onSelect(event)}
                onKeyDown={(keyEvent) => {
                  if (keyEvent.key === "Enter" || keyEvent.key === " ") {
                    keyEvent.preventDefault();
                    onSelect(event);
                  }
                }}
              >
                <td className="city-cell">
                  <strong>{event.city}</strong>
                  <span className="city-icao">{event.icao}</span>
                  <div className="city-date">{day(event.target_date)}</div>
                </td>
                <td className="city-local">
                  {clock ? clock.time : event.local_time}
                  <small>{clock?.zone ?? "local"}</small>
                </td>
                <td>
                  <div className="city-flags">
                    <EventStatusPill status={event.status} />
                    {event.disagreement ? (
                      <Pill
                        tone="warning"
                        title={`An open bracket is priced at least ${Math.round(gapThreshold * 100)} points away from the model`}
                      >
                        Disagree
                      </Pill>
                    ) : null}
                  </div>
                </td>
                <td className="num mono">
                  {temp(event.max_so_far, event.unit)} <span className="muted">/ {temp(event.current_temp, event.unit)}</span>
                </td>
                <td className="num mono">{event.open_tail === null ? "—" : `${(event.open_tail * 100).toFixed(1)}%`}</td>
                <td className="num mono">{ago(event.obs_age_s)}</td>
                <td>
                  {held.length ? (
                    <div className="city-pos">
                      {held.slice(0, 2).map(({ bracket, position }) => (
                        <span key={`${bracket.market_id}-${position.side}`}>
                          <SideTag side={position.side} />{" "}
                          <span className="mono">{shortBracketLabel(bracket.label)}</span>{" "}
                          <span className={`pnl ${pnlClass(position.unrealized_pnl)}`}>
                            {signedMoney(position.unrealized_pnl)}
                          </span>
                        </span>
                      ))}
                    </div>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
                <td className="num mono">{event.exposure > 0 ? money(event.exposure) : "—"}</td>
                <td className="city-arrow" aria-hidden="true">
                  ›
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
