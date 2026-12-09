-- Observation-driven decision engine: cycles, per-event model state, orders and
-- positions. Paper and live share the schema and are separated by ``mode``.

CREATE TABLE IF NOT EXISTS engine_accounts (
    mode TEXT PRIMARY KEY CHECK (mode IN ('paper', 'live')),
    bankroll NUMERIC NOT NULL CHECK (bankroll > 0),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS engine_cycles (
    cycle_id BIGSERIAL PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL,
    events INTEGER NOT NULL,
    candidates INTEGER NOT NULL,
    orders INTEGER NOT NULL,
    halted BOOLEAN NOT NULL,
    cash NUMERIC NOT NULL,
    exposure NUMERIC NOT NULL,
    mark_value NUMERIC NOT NULL,
    equity NUMERIC NOT NULL,
    errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    config JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS engine_cycles_mode_started_idx
    ON engine_cycles (mode, started_at DESC);

CREATE TABLE IF NOT EXISTS engine_event_state (
    event_id TEXT PRIMARY KEY,
    updated_at TIMESTAMPTZ NOT NULL,
    event_slug TEXT NOT NULL,
    station_id TEXT NOT NULL,
    icao TEXT NOT NULL,
    city TEXT NOT NULL,
    target_date DATE NOT NULL,
    unit TEXT NOT NULL,
    local_time TEXT NOT NULL,
    max_so_far NUMERIC,
    current_temp NUMERIC,
    last_obs_at TIMESTAMPTZ,
    analog_days INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    brackets JSONB NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS engine_event_state_date_idx
    ON engine_event_state (target_date DESC);

COMMENT ON COLUMN engine_event_state.status IS
    'ok: priced; or why the event was not priced (no_obs, stale_obs, few_analogs, closed).';
COMMENT ON COLUMN engine_event_state.brackets IS
    'One object per bracket: label, market_id, lower, upper, p, p_lcb, yes_bid, '
    'yes_ask, no_bid, no_ask (null when not fetched).';

CREATE TABLE IF NOT EXISTS engine_orders (
    order_id BIGSERIAL PRIMARY KEY,
    cycle_id BIGINT REFERENCES engine_cycles (cycle_id) ON DELETE SET NULL,
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    created_at TIMESTAMPTZ NOT NULL,
    event_id TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    station_id TEXT NOT NULL,
    city TEXT NOT NULL,
    target_date DATE NOT NULL,
    market_id TEXT NOT NULL,
    bracket_label TEXT NOT NULL,
    token_id TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('YES', 'NO')),
    action TEXT NOT NULL CHECK (action IN ('BUY', 'SELL')),
    reason TEXT NOT NULL,
    prob NUMERIC NOT NULL,
    prob_lcb NUMERIC NOT NULL,
    limit_price NUMERIC NOT NULL,
    requested_shares NUMERIC NOT NULL,
    filled_shares NUMERIC NOT NULL DEFAULT 0,
    avg_price NUMERIC,
    fee NUMERIC NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('filled', 'partial', 'unfilled', 'rejected', 'error')),
    exchange_order_id TEXT,
    detail JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS engine_orders_mode_created_idx
    ON engine_orders (mode, created_at DESC);

CREATE TABLE IF NOT EXISTS engine_positions (
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    token_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    station_id TEXT NOT NULL,
    city TEXT NOT NULL,
    target_date DATE NOT NULL,
    market_id TEXT NOT NULL,
    condition_id TEXT,
    bracket_label TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('YES', 'NO')),
    shares NUMERIC NOT NULL CHECK (shares >= 0),
    cost NUMERIC NOT NULL CHECK (cost >= 0),
    realized_pnl NUMERIC NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('open', 'closed', 'settled')),
    opened_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    closed_at TIMESTAMPTZ,
    mark_bid NUMERIC,
    mark_at TIMESTAMPTZ,
    settle_value NUMERIC,
    PRIMARY KEY (mode, token_id)
);
CREATE INDEX IF NOT EXISTS engine_positions_mode_status_idx
    ON engine_positions (mode, status);

COMMENT ON COLUMN engine_positions.cost IS
    'Cost basis of the shares still held, fees included. Realized P&L of sells '
    'and settlement accumulates in realized_pnl.';
COMMENT ON COLUMN engine_positions.settle_value IS
    'Payout per share at resolution (1 or 0); null until the market resolves.';
