export type Mode = "paper" | "live";
export type Side = "YES" | "NO";
export type Tone = "ok" | "warning" | "critical" | "info" | "neutral";
export type EventStatus = "ok" | "no_obs" | "stale_obs" | "few_analogs" | "closed" | "not_started";
export type OrderAction = "BUY" | "SELL";
export type OrderStatus = "filled" | "partial" | "unfilled" | "rejected" | "error";
export type PositionStatus = "open" | "closed" | "settled";

export interface Meta {
  version: string;
  mode_label: string;
  auth_required: boolean;
  session_hours: number;
}

export interface Me extends Meta {
  authenticated: boolean;
}

export interface Account {
  mode: Mode;
  bankroll: number | null;
  started_at: string;
}

export interface CurvePoint {
  at: string;
  equity: number | null;
  drawdown: number | null;
  drawdown_pct: number | null;
}

export interface Cycle {
  cycle_id: number;
  started_at: string;
  finished_at: string;
  duration_s: number | null;
  age_s: number | null;
  events: number;
  candidates: number;
  orders: number;
  halted: boolean;
  cash: number | null;
  exposure: number | null;
  mark_value: number | null;
  equity: number | null;
  errors: string[];
  /** Model against market measured at the start of the cycle; null before it was recorded. */
  skill: Skill | null;
  /** Strategy the cycle ran (`edge` or `consensus`); null on cycles that predate it. */
  strategy: string | null;
}

export interface Skill {
  n: number;
  events: number;
  /** Mean log loss over resolved tradable predictions; lower is better. */
  model_loss: number | null;
  market_loss: number | null;
  min_n: number;
  min_events: number;
  proven: boolean;
  allows_entries: boolean;
}

export interface Summary {
  mode: Mode;
  now: string;
  account: Account | null;
  kpis: {
    bankroll: number | null;
    equity: number | null;
    cash: number | null;
    exposure: number;
    mark_value: number;
    unrealized_pnl: number;
    unmarked_positions: number;
    realized_pnl: number;
    realized_today: number;
    pnl_today: number | null;
    total_pnl: number | null;
    total_return: number | null;
    open_positions: number;
    orders_today: number;
    fills_today: number;
  };
  last_cycle: Cycle | null;
  curve: CurvePoint[];
  event_status: Record<string, number>;
}

export interface BracketPosition {
  side: Side;
  shares: number;
  cost: number;
  avg_cost: number | null;
  mark_bid: number | null;
  unrealized_pnl: number | null;
}

export interface Bracket {
  label: string;
  market_id: string;
  lower: number | null;
  upper: number | null;
  p: number | null;
  p_lcb: number | null;
  yes_bid: number | null;
  yes_ask: number | null;
  no_bid: number | null;
  no_ask: number | null;
  /** Market-implied YES probability: YES mid, else 1 − NO mid; null without a two-sided book. */
  market_p: number | null;
  /** Model p minus market_p. */
  gap: number | null;
  dead: boolean;
  contains_max: boolean;
  resolved_yes: boolean | null;
  positions: BracketPosition[];
}

export interface EngineEvent {
  event_id: string;
  event_slug: string;
  station_id: string;
  icao: string;
  city: string;
  target_date: string;
  unit: "F" | "C";
  local_time: string;
  max_so_far: number | null;
  current_temp: number | null;
  last_obs_at: string | null;
  obs_age_s: number | null;
  updated_at: string;
  updated_age_s: number | null;
  analog_days: number;
  open_tail: number | null;
  /** The latest report is below the day's high (or the day is over); null while not priced. */
  high_turned: boolean | null;
  /** The engine may enter: open tail within the gate and the high has turned. */
  anchored: boolean;
  /** Anchored event with an open bracket whose |gap| reaches the disagreement threshold. */
  disagreement: boolean;
  status: EventStatus;
  positions: number;
  exposure: number;
  brackets: Bracket[];
}

export interface Events {
  mode: Mode;
  now: string;
  since: string;
  max_open_tail: number;
  disagreement_gap: number;
  events: EngineEvent[];
  cities: number;
  status_counts: Record<string, number>;
}

export interface Position {
  token_id: string;
  event_id: string;
  event_slug: string;
  station_id: string;
  city: string;
  target_date: string;
  market_id: string;
  bracket_label: string;
  side: Side;
  status: PositionStatus;
  shares: number;
  cost: number;
  avg_cost: number | null;
  entry_price: number | null;
  entry_prob: number | null;
  exit_price: number | null;
  invested: number | null;
  mark_bid: number | null;
  mark_at: string | null;
  mark_value: number | null;
  unrealized_pnl: number | null;
  unrealized_pct: number | null;
  realized_pnl: number;
  roi: number | null;
  fees: number;
  settle_value: number | null;
  /** Rule of the last filled SELL (`take_profit`, `fair_value`); null when never sold. */
  exit_reason: string | null;
  opened_at: string;
  closed_at: string | null;
  age_s: number | null;
  hold_s: number | null;
}

/** Average win against average loss over every closed or settled position. */
export interface RiskReward {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number | null;
  gross_win: number;
  gross_loss: number;
  avg_win: number | null;
  avg_loss: number | null;
  profit_factor: number | null;
}

export interface Positions {
  mode: Mode;
  now: string;
  open: Position[];
  history: Position[];
  totals: {
    open_count: number;
    open_cost: number;
    mark_value: number;
    unrealized_pnl: number;
    closed_count: number;
    realized_pnl: number;
    risk: RiskReward;
  };
}

export interface Order {
  order_id: number;
  cycle_id: number | null;
  created_at: string;
  event_slug: string;
  city: string;
  target_date: string;
  market_id: string;
  bracket_label: string;
  token_id: string;
  side: Side;
  action: OrderAction;
  reason: string;
  prob: number | null;
  prob_lcb: number | null;
  limit_price: number | null;
  requested_shares: number | null;
  filled_shares: number;
  avg_price: number | null;
  notional: number | null;
  fee: number;
  status: OrderStatus;
  exchange_order_id: string | null;
  detail: Record<string, unknown>;
}

export interface OrderFilters {
  city?: string;
  action?: OrderAction;
  status?: OrderStatus;
  limit?: number;
}

export interface Orders {
  mode: Mode;
  now: string;
  filters: { city: string | null; action: OrderAction | null; status: OrderStatus | null; limit: number };
  orders: Order[];
  facets: {
    cities: Record<string, number>;
    actions: Record<string, number>;
    statuses: Record<string, number>;
    total: number;
  };
}

export interface TradeStats {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number | null;
  realized_pnl: number;
  invested: number;
  roi: number | null;
  avg_roi: number | null;
  profit_factor: number | null;
}

export interface GroupStats extends TradeStats {
  open: number;
  unrealized_pnl: number;
  fees: number;
}

export interface DailyPnl {
  day: string;
  equity: number | null;
  pnl: number | null;
  realized_pnl: number;
  trades: number;
}

export interface Performance {
  mode: Mode;
  now: string;
  account: Account | null;
  totals: TradeStats & {
    open: number;
    unrealized_pnl: number;
    fees: number;
    best: number | null;
    worst: number | null;
    avg_hold_s: number | null;
    max_drawdown: number | null;
    max_drawdown_pct: number | null;
    equity: number | null;
    total_return: number | null;
  };
  curve: CurvePoint[];
  daily: DailyPnl[];
  by_city: (GroupStats & { city: string })[];
  by_side: (GroupStats & { side: Side })[];
  equity_split: EquitySplit;
}

export interface EquitySplitPoint {
  at: string;
  realized: number | null;
  marked: number | null;
  drawdown: number | null;
  drawdown_pct: number | null;
  marked_drawdown: number | null;
  marked_drawdown_pct: number | null;
}

/** Realized equity (cash + open cost basis) against marked equity (cash + bids). */
export interface EquitySplit {
  points: EquitySplitPoint[];
  realized: number | null;
  marked: number | null;
  max_drawdown: number | null;
  max_drawdown_pct: number | null;
  marked_max_drawdown: number | null;
  marked_max_drawdown_pct: number | null;
}

export type JournalExit = "open" | "settled_won" | "settled_lost" | "sold";
export type JournalOutcome = "open" | "win" | "loss";

export interface JournalEntry {
  token_id: string;
  event_slug: string;
  city: string;
  target_date: string;
  bracket_label: string;
  side: Side;
  status: PositionStatus;
  opened_at: string;
  closed_at: string | null;
  hold_s: number | null;
  entry_prob: number | null;
  entry_price: number | null;
  shares: number;
  invested: number | null;
  fees: number;
  exit: JournalExit;
  exit_reason: string | null;
  exit_price: number | null;
  outcome: JournalOutcome;
  realized_pnl: number;
  unrealized_pnl: number | null;
  roi: number | null;
}

export interface CalibrationStats {
  trades: number;
  wins: number;
  win_rate: number | null;
  avg_p: number | null;
  avg_entry_price: number | null;
  realized_pnl: number;
}

export interface CalibrationBucket extends CalibrationStats {
  lo: number;
  hi: number;
}

export interface Journal {
  mode: Mode;
  now: string;
  trades: JournalEntry[];
  facets: {
    cities: Record<string, number>;
    outcomes: Record<JournalOutcome, number>;
    total: number;
  };
  calibration: {
    buckets: CalibrationBucket[];
    totals: CalibrationStats;
  };
}

export interface MetarFreshness {
  icao: string;
  station_id: string;
  cities: string;
  observed_at: string | null;
  fetched_at: string | null;
  temp_c: number | null;
  engine_obs_at: string | null;
  age_s: number | null;
  tone: Tone;
}

export interface DataHealthRow {
  source: string;
  status: string;
  last_ts: string | null;
  lag_s: number | null;
  updated_at: string;
  age_s: number | null;
}

export interface SystemView {
  mode: Mode;
  now: string;
  account: Account | null;
  cycles: Cycle[];
  stats_24h: {
    cycles: number;
    avg_duration_s: number | null;
    max_duration_s: number | null;
    error_cycles: number;
    halted_cycles: number;
    orders: number;
  };
  config: Record<string, unknown> | null;
  config_cycle_id: number | null;
  config_at: string | null;
  event_status: Record<string, number>;
  metar: MetarFreshness[];
  data_health: DataHealthRow[];
}

export interface EnginePolicy {
  min_prob: number;
  min_edge: number;
  fee_rate: number;
  kelly_fraction: number;
  max_order_fraction: number;
  max_event_fraction: number;
  max_total_fraction: number;
  take_profit: number;
  exit_margin: number;
  min_notional: number;
}

export interface ConsensusRuleConfig {
  min_market: number;
  min_model: number;
  max_price: number;
  stake: number;
  max_exposure: number;
}

/** The public engine configuration a cycle records (older cycles may lack keys). */
export interface EngineConfigView {
  mode?: Mode;
  bankroll?: number;
  strategy?: "edge" | "consensus";
  policy?: Partial<EnginePolicy>;
  consensus?: Partial<ConsensusRuleConfig>;
  forecast_weight?: number;
  forecast_max_age_min?: number;
  interval_s?: number;
  stations?: string[] | null;
  window_days?: number;
  min_analogs?: number;
  max_open_tail?: number;
  max_obs_age_min?: number;
  report_guard_min?: number;
  min_drop?: number;
  skill_min_n?: number;
  skill_days?: number;
  daily_loss_limit?: number;
  rebuy_cooldown_min?: number;
  notifications?: boolean;
  [key: string]: unknown;
}

export interface ConfigChange {
  key: string;
  kind: "added" | "removed" | "changed";
  old: unknown;
  new: unknown;
}

export interface ConfigHistoryEntry {
  cycle_id: number;
  at: string;
  initial: boolean;
  changes: ConfigChange[];
}

export interface StrategyStation {
  icao: string;
  station_id: string;
  cities: string;
  unit: string;
  events: number;
  priced: number;
}

export interface ConsensusBrakeLoss {
  city: string;
  bracket_label: string;
  side: Side;
  pnl: number;
  closed_at: string;
  status: PositionStatus;
}

export interface ConsensusBrakeView {
  active: boolean;
  reason: string | null;
  reset_at: string | null;
  recent: number;
  max_losses: number;
  drawdown: number;
  considered: number;
  total_results: number;
  losses: ConsensusBrakeLoss[];
}

export interface StrategyView {
  mode: Mode;
  now: string;
  account: Account | null;
  config: EngineConfigView | null;
  config_cycle_id: number | null;
  config_at: string | null;
  skill: Skill | null;
  consensus_brake: ConsensusBrakeView | null;
  defaults: EngineConfigView;
  stations: StrategyStation[];
  station_days: number;
  history: ConfigHistoryEntry[];
}

/** Quantiles of the final daily high, in the ladder unit. */
export interface Outlook {
  p10: number;
  p50: number;
  p90: number;
}

export interface TodayEventExtra {
  timezone: string;
  outlook: Outlook | null;
  /** End of the local target day (never before Gamma's endDate). */
  closes_at: string | null;
}

export interface TodayStation {
  station_id: string;
  icao: string;
  city: string;
  timezone: string;
  unit: "F" | "C";
  lat: number;
  lon: number;
}

export interface TodayContext {
  now: string;
  stations: TodayStation[];
  events: Record<string, TodayEventExtra>;
}

export interface ObservationPoint {
  /** Local minute of the target day. */
  minute: number;
  /** Settlement value in the ladder unit. */
  value: number;
}

export interface EventObservations {
  event_id: string;
  icao: string;
  city: string;
  target_date: string;
  unit: "F" | "C";
  timezone: string;
  day_start: string;
  /** Local minute now; null before the target day, 1440 after it. */
  now_minute: number | null;
  max_so_far: number | null;
  outlook: Outlook | null;
  /** Bracket edges, ascending. */
  bounds: number[];
  points: ObservationPoint[];
}
