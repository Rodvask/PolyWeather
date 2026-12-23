import type { Bracket, BracketPosition, EngineEvent, TodayStation } from "@/api/types";

/** Polymarket taker fee rate on weather markets (per share: rate · price · (1 − price)). */
export const FEE_RATE = 0.01;
/** Rows whose edge is at least this (negative = still short of an edge) make the list. */
export const NEAR_EDGE = -0.03;
export const OPPORTUNITY_LIMIT = 10;
/** One-sided 90% Wilson bound, the engine's `wilson_bounds` default. */
const WILSON_Z = 1.2816;
// Float slack so a gap of exactly the threshold is flagged, matching the API.
export const GAP_EPS = 1e-9;

export function feePerShare(price: number, rate = FEE_RATE): number {
  return rate * price * (1 - price);
}

/**
 * Upper Wilson bound of a model probability over `n` analog days. The engine
 * buys NO against `1 − p_ucb`; the event state stores only `p` and `p_lcb`, and
 * `p = hits / n` exactly, so the bound is recomputed from the hit count.
 */
export function wilsonUpper(p: number, n: number, z = WILSON_Z): number {
  if (n <= 0) return 1;
  const hits = Math.round(p * n);
  const phat = hits / n;
  const denominator = 1 + (z * z) / n;
  const centre = (phat + (z * z) / (2 * n)) / denominator;
  const half = (z * Math.sqrt((phat * (1 - phat)) / n + (z * z) / (4 * n * n))) / denominator;
  return Math.min(1, centre + half);
}

export function disagrees(bracket: Bracket, gapThreshold: number): boolean {
  return bracket.gap !== null && Math.abs(bracket.gap) >= gapThreshold - GAP_EPS;
}

/** An unresolved bracket the high can still land in. */
export function isOpenBracket(bracket: Bracket): boolean {
  return !bracket.dead && (bracket.resolved_yes === null || bracket.resolved_yes === undefined);
}

/** Below these the model and the market both call a bracket out of play. */
export const QUIET_P = 0.005;
export const QUIET_MARKET = 0.01;

/**
 * A bracket with nothing to show: model and market both near zero, no
 * position, not the bracket holding today's high and not a resolved winner.
 */
export function isQuietBracket(bracket: Bracket): boolean {
  return (
    !bracket.positions.length &&
    !bracket.contains_max &&
    bracket.resolved_yes !== true &&
    (bracket.p ?? 0) < QUIET_P &&
    (bracket.market_p ?? 0) < QUIET_MARKET
  );
}

export type LadderSegment =
  | { kind: "row"; bracket: Bracket }
  | { kind: "fold"; key: string; brackets: Bracket[] };

/** Ladder rows in order, with each run of two or more quiet brackets folded into one segment. */
export function foldLadder(brackets: Bracket[]): LadderSegment[] {
  const segments: LadderSegment[] = [];
  let run: Bracket[] = [];
  const flush = () => {
    if (run.length > 1) segments.push({ kind: "fold", key: run[0].market_id, brackets: run });
    else if (run.length) segments.push({ kind: "row", bracket: run[0] });
    run = [];
  };
  for (const bracket of brackets) {
    if (isQuietBracket(bracket)) {
      run.push(bracket);
      continue;
    }
    flush();
    segments.push({ kind: "row", bracket });
  }
  flush();
  return segments;
}

/** `11°C or higher` -> `≥11°C`, `43°F or below` -> `≤43°F`; other labels unchanged. */
export function shortBracketLabel(label: string): string {
  const match = /^(.*?)\s+or\s+(higher|above|below|lower)$/i.exec(label.trim());
  if (!match) return label;
  return `${/higher|above/i.test(match[2]) ? "≥" : "≤"}${match[1]}`;
}

export interface Opportunity {
  key: string;
  event: EngineEvent;
  bracket: Bracket;
  side: "YES" | "NO";
  /** Model probability of the side. */
  p: number;
  /** Conservative (lower-bound) probability of the side, what the engine trades on. */
  lcb: number;
  ask: number;
  fee: number;
  /** lcb − ask − fee, per share. */
  edge: number;
  disagrees: boolean;
  position: BracketPosition | undefined;
}

function sideOpportunity(
  event: EngineEvent,
  bracket: Bracket,
  side: "YES" | "NO",
  gapThreshold: number,
): Opportunity | null {
  if (bracket.p === null || bracket.p_lcb === null) return null;
  const ask = side === "YES" ? bracket.yes_ask : bracket.no_ask;
  if (ask === null || ask <= 0 || ask >= 1) return null;
  const p = side === "YES" ? bracket.p : 1 - bracket.p;
  const lcb = side === "YES" ? bracket.p_lcb : 1 - wilsonUpper(bracket.p, event.analog_days);
  const fee = feePerShare(ask);
  return {
    key: `${event.event_id}:${bracket.market_id}:${side}`,
    event,
    bracket,
    side,
    p,
    lcb,
    ask,
    fee,
    edge: lcb - ask - fee,
    disagrees: disagrees(bracket, gapThreshold),
    position: bracket.positions.find((position) => position.side === side) ?? bracket.positions[0],
  };
}

/** Tradable events: anchored, priced, with a live ladder. */
export function isTradable(event: EngineEvent): boolean {
  return event.anchored && event.status === "ok";
}

/** Best side per open bracket of each tradable event, edge-ranked, within `NEAR_EDGE`. */
export function opportunities(events: EngineEvent[], gapThreshold: number): Opportunity[] {
  const rows: Opportunity[] = [];
  for (const event of events) {
    if (!isTradable(event)) continue;
    for (const bracket of event.brackets) {
      if (!isOpenBracket(bracket)) continue;
      const yes = sideOpportunity(event, bracket, "YES", gapThreshold);
      const no = sideOpportunity(event, bracket, "NO", gapThreshold);
      const best = !yes ? no : !no ? yes : yes.edge >= no.edge ? yes : no;
      if (best && best.edge >= NEAR_EDGE) rows.push(best);
    }
  }
  rows.sort((a, b) => b.edge - a.edge || a.event.city.localeCompare(b.event.city));
  return rows.slice(0, OPPORTUNITY_LIMIT);
}

export type StationState = "held" | "anchored" | "open" | "closed" | "none";

export const STATION_STATES: { state: StationState; label: string; title: string }[] = [
  { state: "held", label: "Position held", title: "We hold a position on one of its events" },
  { state: "anchored", label: "Anchored", title: "Priced, and the high is unlikely to climb much further" },
  { state: "open", label: "Open", title: "Priced or quoted, but the high can still move a lot" },
  { state: "closed", label: "Closed", title: "Every event of the station is closed" },
  { state: "none", label: "No data", title: "No priced or quoted event yet" },
];

// Closed only when nothing else is going on at the station.
const RANK: Record<StationState, number> = { held: 0, anchored: 1, open: 2, none: 3, closed: 4 };

function quoted(event: EngineEvent): boolean {
  return event.brackets.some(
    (bracket) => bracket.yes_bid !== null || bracket.yes_ask !== null || bracket.no_bid !== null || bracket.no_ask !== null,
  );
}

export function eventState(event: EngineEvent): StationState {
  if (event.positions) return "held";
  if (event.status === "closed") return "closed";
  if (event.anchored) return "anchored";
  if (event.status === "ok" || quoted(event)) return "open";
  return "none";
}

export type RailTab = "held" | "anchored" | "all";

/** Whether the event's local day has ended (or the ladder is already closed). */
export function eventEnded(event: EngineEvent, extra: { closes_at: string | null } | undefined, now: number): boolean {
  if (event.status === "closed") return true;
  if (!extra?.closes_at) return false;
  const closesAt = Date.parse(extra.closes_at);
  return Number.isFinite(closesAt) && closesAt <= now;
}

/** The rail filter that shows an event, preferring its most actionable group. */
export function railTabFor(event: EngineEvent, ended = false): RailTab {
  if (event.positions) return "held";
  if (event.anchored && !ended) return "anchored";
  return "all";
}

export function tabIncludes(tab: RailTab, event: EngineEvent, ended = false): boolean {
  if (tab === "all") return true;
  if (tab === "held") return event.positions > 0;
  return event.anchored && !ended && event.positions === 0;
}

/** Held first, then anchored, then live events; newest day first within a city. */
export function sortTodayEvents(events: EngineEvent[]): EngineEvent[] {
  const rank = (event: EngineEvent) => (event.positions ? 0 : event.anchored ? 1 : event.status === "closed" ? 3 : 2);
  return [...events].sort(
    (a, b) => rank(a) - rank(b) || a.city.localeCompare(b.city) || b.target_date.localeCompare(a.target_date),
  );
}

export interface MapStation extends TodayStation {
  state: StationState;
  events: EngineEvent[];
}

/** Each station with the most actionable state across its events. */
export function mapStations(stations: TodayStation[], events: EngineEvent[]): MapStation[] {
  const byStation = new Map<string, EngineEvent[]>();
  for (const event of events) {
    const list = byStation.get(event.station_id) ?? [];
    list.push(event);
    byStation.set(event.station_id, list);
  }
  return stations.map((station) => {
    const list = byStation.get(station.station_id) ?? [];
    let state: StationState | null = null;
    for (const event of list) {
      const next = eventState(event);
      if (state === null || RANK[next] < RANK[state]) state = next;
    }
    return { ...station, state: state ?? "none", events: list };
  });
}
