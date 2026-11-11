CREATE TABLE IF NOT EXISTS price_history (
    token_id TEXT NOT NULL,
    market_id TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    price NUMERIC NOT NULL,
    fidelity_min INTEGER NOT NULL,
    source TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (token_id, observed_at)
);

CREATE INDEX IF NOT EXISTS price_history_market_observed_idx
    ON price_history (market_id, observed_at DESC);
