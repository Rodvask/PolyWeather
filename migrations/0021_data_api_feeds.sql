-- Historical Polymarket Data API v2 feeds.
-- Kept separate from trade_ticks: Data API `side` is the wallet's side and
-- its timestamps are block timestamps with one-second resolution.

CREATE TABLE IF NOT EXISTS data_api_trades (
    row_hash TEXT PRIMARY KEY,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    proxy_wallet TEXT,
    side TEXT,
    price NUMERIC NOT NULL,
    size NUMERIC NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    transaction_hash TEXT,
    outcome_index INTEGER,
    raw JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS data_api_trades_condition_observed_idx
    ON data_api_trades (condition_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS data_api_trades_token_observed_idx
    ON data_api_trades (token_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS data_api_activity (
    row_hash TEXT PRIMARY KEY,
    proxy_wallet TEXT NOT NULL,
    condition_id TEXT,
    token_id TEXT,
    activity_type TEXT NOT NULL,
    side TEXT,
    price NUMERIC,
    size NUMERIC,
    usdc_size NUMERIC,
    observed_at TIMESTAMPTZ NOT NULL,
    transaction_hash TEXT,
    outcome_index INTEGER,
    raw JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS data_api_activity_wallet_observed_idx
    ON data_api_activity (proxy_wallet, observed_at DESC);
CREATE INDEX IF NOT EXISTS data_api_activity_condition_observed_idx
    ON data_api_activity (condition_id, observed_at DESC);
