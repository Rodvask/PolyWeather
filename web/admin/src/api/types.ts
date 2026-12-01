export type Tone = "ok" | "warning" | "critical" | "neutral" | "info";

export interface HealthCounts {
  critical: number;
  warning: number;
  ok: number;
}

export interface HealthItem {
  source: string;
  status: string;
  last_ts: string | null;
  age_s: number | null;
  max_age_s: number | null;
  optional: boolean;
  description: string;
  issue: string | null;
  severity: string;
  tone: Tone;
}

export interface Health {
  items: HealthItem[];
  counts: HealthCounts;
  healthy: boolean;
}

export interface LatestWrites {
  quote?: string | null;
  book?: string | null;
  label?: string | null;
  prediction?: string | null;
  forecast?: string | null;
  decision?: string | null;
  model?: string | null;
}

export interface LineLabel {
  x: number;
  label: string;
}

export interface LineChartData {
  empty: boolean;
  width: number;
  height: number;
  padding?: number;
  line?: string;
  area?: string;
  labels: LineLabel[];
  maximum?: number;
  last?: number;
  last_x?: number;
  last_y?: number;
}

export interface Bar {
  x: number;
  y: number;
  w: number;
  h: number;
  tone: "positive" | "negative";
  label: string;
  value: number;
}

export interface BarChartData {
  empty: boolean;
  width: number;
  height: number;
  padding?: number;
  zero_y: number;
  bars: Bar[];
  maximum?: number;
}

export interface Activity {
  points: [string, number, number][];
  quote_chart: LineChartData;
  book_chart: LineChartData;
  quote_total: number;
  book_total: number;
}

export interface PaperSummary {
  total: number;
  buys: number;
  open_buys: number;
  settled_buys: number;
  wins: number;
  losses: number;
  cost: number;
  fees: number;
  pnl: number;
  open_notional: number;
  win_rate: number | null;
}

export interface PredictionRun {
  run_id: number;
  as_of: string;
  target_date: string;
  model: string;
  model_version: string;
  lead_days: number | null;
  data_cutoff: string | null;
  brackets: number;
  stations: number;
  best_edge: number | null;
}

export type DecisionKind = "BUY" | "NO_EDGE" | "DUPLICATE_EVENT";

/** Contract the paper fill bought: YES pays when the bracket settles. */
export type DecisionSide = "YES" | "NO";

export interface Decision {
  decision_id: number;
  decision: DecisionKind;
  side: DecisionSide;
  station_id: string;
  statistic: string;
  bracket_label: string;
  probability_lcb: number;
  best_ask: number | null;
  net_edge: number;
  fill_shares: number;
  fill_average_price: number;
  fill_notional: number;
  fill_fee: number;
  pnl: number | null;
  outcome: boolean | null;
  created_at: string;
  settled_at: string | null;
  target_date: string;
  model: string;
  model_version: string;
}

export interface OpenPosition {
  decision_id: number;
  side: DecisionSide;
  station_id: string;
  statistic: string;
  bracket_label: string;
  fill_shares: number;
  fill_average_price: number;
  fill_notional: number;
  net_edge: number;
  book_observed_at: string;
  target_date: string;
  model_version: string;
}

export interface Overview {
  health: Health;
  activity: Activity;
  paper: PaperSummary;
  counts: Record<string, number>;
  latest: LatestWrites;
  recent_runs: PredictionRun[];
  recent_decisions: Decision[];
  champions: ModelVersion[];
  nowcasts: ModelVersion[];
  predictions_24h: number;
  decisions_24h: number;
}

export interface ModelVersion {
  model_version: string;
  model_family: string;
  created_at: string;
  data_cutoff: string;
  config: Record<string, unknown>;
  artifact_path?: string;
  artifact_sha256: string;
  status: string;
}

export interface ModelMix {
  model: string;
  model_version: string;
  runs: number;
  last_run: string;
  first_target: string;
  last_target: string;
}

export interface VersionRow {
  model_version: string;
  model_family: string;
  created_at: string;
  data_cutoff: string;
  status: string;
  artifact_sha256: string;
  lead_days: number | null;
}

export interface Evaluation {
  evaluation_id: number;
  model_version: string;
  window_start: string;
  window_end: string;
  n_ladders: number;
  n_brackets: number;
  brier: number;
  logloss: number;
  top1: number;
  is_best: boolean;
  promote: boolean;
  current_champion: boolean;
  reason: string;
  evaluated_at: string;
}

export interface Promotion {
  promotion_id: number;
  action: string;
  model_version: string;
  previous_version: string | null;
  reason: string | null;
  scores: Record<string, unknown> | null;
  created_at: string;
}

export interface Models {
  champions: ModelVersion[];
  nowcasts: ModelVersion[];
  nowcast_age: number | null;
  mix: ModelMix[];
  versions: VersionRow[];
  evaluations: Evaluation[];
  promotions: Promotion[];
}

export interface StationPnl {
  station_id: string;
  buys: number;
  settled: number;
  wins: number;
  pnl: number;
}

export interface Paper {
  summary: PaperSummary;
  decisions: Decision[];
  open_positions: OpenPosition[];
  by_station: StationPnl[];
  pnl: { points: [string, number][]; chart: BarChartData };
}

export interface LabelCoverage {
  station_id: string;
  statistic: string;
  labels: number;
  first_target: string;
  last_target: string;
  latest_resolve: string;
}

export interface DataHealth {
  health: Health;
  counts: Record<string, number>;
  latest: LatestWrites;
  labels: LabelCoverage[];
}

export interface DriftSummary {
  scopes?: number;
  ok?: number;
  warning?: number;
  drift?: number;
  insufficient?: number;
  min_risk_multiplier?: number;
  skipped_unit?: number;
}

export interface DriftReport {
  report_id: number;
  generated_at: string;
  start_date: string;
  end_date: string;
  complete: boolean;
  summary: DriftSummary;
}

export interface SchedulerRow {
  source: string;
  status: string;
  last_ts: string | null;
  updated_at: string | null;
}

export interface ReadinessCheck {
  label: string;
  state: "ok" | "warning";
  detail: string;
}

export interface Ops {
  health: Health;
  champions: ModelVersion[];
  nowcasts: ModelVersion[];
  latest: LatestWrites;
  drift: DriftReport | null;
  schedulers: Record<string, SchedulerRow>;
  nowcast_age: number | null;
  refresh_age: number | null;
  checks: ReadinessCheck[];
}

export interface Meta {
  version: string;
  mode_label: string;
  auth_required: boolean;
  session_hours: number;
}

export interface Me extends Meta {
  authenticated: boolean;
}
