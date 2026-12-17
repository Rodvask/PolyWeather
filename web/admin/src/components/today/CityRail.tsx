import { useEffect, useRef, useState } from "react";
import type { EngineEvent, TodayEventExtra } from "@/api/types";
import { SideTag, eventStatusLabel } from "@/components/ui";
import { localClock } from "@/components/today/Clock";
import {
  type RailTab,
  eventEnded,
  eventState,
  shortBracketLabel,
  tabIncludes,
} from "@/components/today/model";
import { pct, pnlClass, signedMoney, temp } from "@/lib/format";
import { useNow } from "@/lib/live";

const TABS: { id: RailTab; label: string }[] = [
  { id: "held", label: "Held" },
  { id: "anchored", label: "Anchored" },
  { id: "all", label: "All" },
];

function matches(event: EngineEvent, needle: string): boolean {
  return !needle || `${event.city} ${event.icao}`.toLowerCase().includes(needle);
}

function rowMeta(event: EngineEvent, ended: boolean): string {
  if (event.positions) return "";
  if (ended) return event.status === "closed" ? "Closed" : "Awaiting resolution";
  if (event.anchored) return event.open_tail === null ? "Anchored" : `Anchored · tail ${pct(event.open_tail, 0)}`;
  return eventStatusLabel(event.status);
}

/** City list for Today's focus workspace: held, anchored or every station, with a live local clock. */
export function CityRail({
  events,
  extras,
  selectedEventId,
  search,
  onSearch,
  tab,
  onTabChange,
  onSelect,
}: {
  events: EngineEvent[];
  extras: Record<string, TodayEventExtra> | undefined;
  selectedEventId: string | undefined;
  search: string;
  onSearch: (next: string) => void;
  tab: RailTab;
  onTabChange: (next: RailTab) => void;
  onSelect: (event: EngineEvent) => void;
}) {
  const now = useNow(30_000);
  const listRef = useRef<HTMLDivElement>(null);
  const [moreRight, setMoreRight] = useState(false);
  const needle = search.trim().toLowerCase();
  const endedFor = (event: EngineEvent) => eventEnded(event, extras?.[event.event_id], now);
  const counts: Record<RailTab, number> = {
    held: events.filter((event) => event.positions > 0).length,
    anchored: events.filter((event) => event.anchored && event.positions === 0 && !endedFor(event)).length,
    all: events.length,
  };
  const matching = events.filter((event) => matches(event, needle));
  const sections: { key: string; label: string; count: number; events: EngineEvent[] }[] = [];
  if (tab === "all") {
    const groups: { key: string; label: string; rank: (event: EngineEvent) => boolean }[] = [
      { key: "held", label: "Positions", rank: (event) => event.positions > 0 },
      {
        key: "anchored",
        label: "Anchored",
        rank: (event) => event.anchored && event.positions === 0 && !endedFor(event),
      },
      {
        key: "live",
        label: "Market open",
        rank: (event) => !event.anchored && event.positions === 0 && !endedFor(event),
      },
      {
        key: "ended",
        label: "Awaiting resolution",
        rank: (event) => event.positions === 0 && endedFor(event),
      },
    ];
    for (const group of groups) {
      const list = matching.filter(group.rank);
      if (list.length) sections.push({ key: group.key, label: group.label, count: list.length, events: list });
    }
  } else {
    const list = matching.filter((event) => tabIncludes(tab, event, endedFor(event)));
    if (list.length) {
      sections.push({
        key: tab,
        label: tab === "held" ? "Positions" : "Anchored",
        count: list.length,
        events: list,
      });
    }
  }

  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const update = () => setMoreRight(list.scrollLeft + list.clientWidth < list.scrollWidth - 2);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(list);
    list.addEventListener("scroll", update, { passive: true });
    document.fonts.ready.then(update).catch(() => {});
    return () => {
      observer.disconnect();
      list.removeEventListener("scroll", update);
    };
  }, [search, tab, events, selectedEventId]);

  useEffect(() => {
    const list = listRef.current;
    if (!list || !selectedEventId) return;
    const row = list.querySelector<HTMLElement>(`[data-event-id="${CSS.escape(selectedEventId)}"]`);
    if (!row) return;
    const rowRect = row.getBoundingClientRect();
    const listRect = list.getBoundingClientRect();
    const left = rowRect.left - listRect.left + list.scrollLeft;
    const right = left + rowRect.width;
    if (left < list.scrollLeft) list.scrollLeft = Math.max(0, left - 8);
    else if (right > list.scrollLeft + list.clientWidth) list.scrollLeft = right - list.clientWidth + 8;
  }, [selectedEventId, tab, search]);

  return (
    <aside className="card city-rail" aria-label="Cities">
      <div className="rail-head">
        <div className="rail-title">Cities</div>
        <input
          className="input rail-search"
          type="search"
          placeholder="Search city or ICAO…"
          aria-label="Filter cities by city or ICAO"
          value={search}
          onChange={(event) => onSearch(event.target.value)}
        />
      </div>
      <div className="rail-tabs" role="tablist" aria-label="City groups">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            className={tab === item.id ? "active" : ""}
            onClick={() => onTabChange(item.id)}
          >
            {item.label} <span className="rail-tab-count mono">{counts[item.id]}</span>
          </button>
        ))}
      </div>
      <div className={`rail-list${moreRight ? " has-more-right" : ""}`} role="tabpanel" ref={listRef}>
        {sections.length ? (
          sections.map((section) => (
            <section key={section.key} className="rail-group">
              <div className="rail-group-head">
                <span>{section.label}</span>
                <span className="mono">{section.count}</span>
              </div>
              {section.events.map((event) => {
                const held = event.brackets
                  .flatMap((bracket) => bracket.positions.map((position) => ({ bracket, position })))
                  [0];
                const state = eventState(event);
                const tz = extras?.[event.event_id]?.timezone;
                const clock = tz ? localClock(now, tz) : null;
                const selected = event.event_id === selectedEventId;
                const pnl = held?.position.unrealized_pnl ?? null;
                return (
                  <button
                    key={event.event_id}
                    type="button"
                    className={`city-row${selected ? " selected" : ""}`}
                    aria-current={selected ? "true" : undefined}
                    data-event-id={event.event_id}
                    onClick={() => onSelect(event)}
                    title={`${event.city} (${event.icao}) · ${event.anchored ? "anchored" : eventStatusLabel(event.status)}`}
                  >
                    <span className={`city-dot state-${state}`} aria-hidden="true" />
                    <span className="city-main">
                      <span className="city-name">
                        {event.city} <span className="city-icao">{event.icao}</span>
                      </span>
                      <span className="city-meta">
                        {held ? (
                          <>
                            <SideTag side={held.position.side} />{" "}
                            {shortBracketLabel(held.bracket.label)}
                            {pnl !== null ? (
                              <span className={`pnl ${pnlClass(pnl)}`}> {signedMoney(pnl)}</span>
                            ) : null}
                          </>
                        ) : (
                          rowMeta(event, endedFor(event))
                        )}
                      </span>
                    </span>
                    <span className="city-right">
                      <b className="mono">{temp(event.current_temp, event.unit)}</b>
                      <span className="mono" title={tz}>
                        {clock ? clock.time : event.local_time}
                      </span>
                    </span>
                  </button>
                );
              })}
            </section>
          ))
        ) : (
          <div className="rail-empty">
            {needle ? `No city matches “${search.trim()}”.` : "No cities in this group yet."}
          </div>
        )}
      </div>
    </aside>
  );
}
