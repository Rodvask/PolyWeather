import type { EngineEvent, Order, Position, Tone } from "@/api/types";

/** `YYYY-MM-DD` of a timestamp in UTC, or null. */
export function utcDay(value: string | null | undefined): string | null {
  if (!value) return null;
  const at = Date.parse(value);
  return Number.isNaN(at) ? null : new Date(at).toISOString().slice(0, 10);
}

/** Consecutive runs of rows sharing a key, in input order (rows arrive sorted). */
export function groupRuns<T>(rows: T[], key: (row: T) => string): { key: string; rows: T[] }[] {
  const groups: { key: string; rows: T[] }[] = [];
  for (const row of rows) {
    const value = key(row);
    const last = groups[groups.length - 1];
    if (last && last.key === value) last.rows.push(row);
    else groups.push({ key: value, rows: [row] });
  }
  return groups;
}

/** Engine state of the held bracket: model probability for the held side and the event around it. */
export interface HeldContext {
  event: EngineEvent;
  /** Model probability that the held side pays out: p for YES, 1 − p for NO. */
  modelP: number | null;
}

export function heldContext(position: Position, events: Map<string, EngineEvent>): HeldContext | null {
  const event = events.get(position.event_id);
  if (!event) return null;
  const p = event.brackets.find((row) => row.market_id === position.market_id)?.p;
  return { event, modelP: p === null || p === undefined ? null : position.side === "YES" ? p : 1 - p };
}

/** Entry price of an open position: average cost per share, fees included. */
export function entryOf(position: Position): number | null {
  return position.avg_cost ?? position.entry_price;
}

/** The bid fell below half the entry price. */
export function isAtRisk(position: Position): boolean {
  const entry = entryOf(position);
  return position.mark_bid !== null && entry !== null && position.mark_bid < entry / 2;
}

export type Outcome = "won" | "lost" | "sold";

export function outcomeOf(position: Position): Outcome {
  if (position.status === "settled") return (position.settle_value ?? 0) > 0 ? "won" : "lost";
  return "sold";
}

export const OUTCOME_LABEL: Record<Outcome, string> = { won: "Won", lost: "Lost", sold: "Sold" };

export function outcomeTone(position: Position): Tone {
  const outcome = outcomeOf(position);
  if (outcome === "won") return "ok";
  if (outcome === "lost") return "critical";
  return position.realized_pnl > 0.005 ? "ok" : position.realized_pnl < -0.005 ? "critical" : "neutral";
}

const ROUTES: Record<string, string> = {
  take_profit: "Take profit",
  fair_value: "Fair value",
  settled: "Settled",
};

/** Exit route: settlement, else the rule of the last SELL. */
export function exitRouteOf(position: Position): string | null {
  if (position.status === "settled") return "settled";
  return position.exit_reason;
}

export function routeLabel(route: string | null): string {
  if (!route) return "—";
  return ROUTES[route] ?? route.replace(/_/g, " ");
}

/** An order reason: `fair_value: bid=0.760 p=0.737 avg=0.760` -> route + numbers. */
export interface ParsedReason {
  route: string | null;
  values: Record<string, number>;
}

export function parseReason(reason: string | null | undefined): ParsedReason {
  const text = reason ?? "";
  const head = /^\s*([a-z_]+)\s*:/.exec(text);
  const values: Record<string, number> = {};
  for (const match of text.matchAll(/([a-z_]+)=(-?\d+(?:\.\d+)?)/g)) {
    values[match[1]] = Number(match[2]);
  }
  return { route: head ? head[1] : null, values };
}

/** Cash moved by an order: buys pay notional + fee, sells receive notional − fee. */
export function cashFlowOf(order: Order): number | null {
  if (order.notional === null) return null;
  return order.action === "BUY" ? -(order.notional + order.fee) : order.notional - order.fee;
}
