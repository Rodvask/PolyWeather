CREATE TABLE IF NOT EXISTS shadow_decisions (
    decision_id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES prediction_runs (run_id) ON DELETE CASCADE,
    prediction_id BIGINT NOT NULL REFERENCES bracket_predictions (prediction_id) ON DELETE CASCADE,
    config_hash TEXT NOT NULL,
    config JSONB NOT NULL,
    event_id TEXT,
    station_id TEXT NOT NULL,
    statistic TEXT NOT NULL,
    market_id TEXT NOT NULL,
    yes_token TEXT,
    bracket_label TEXT NOT NULL,
    probability NUMERIC NOT NULL CHECK (probability >= 0 AND probability <= 1),
    probability_lcb NUMERIC NOT NULL CHECK (probability_lcb >= 0 AND probability_lcb <= 1),
    book_observed_at TIMESTAMPTZ NOT NULL,
    best_ask NUMERIC CHECK (best_ask IS NULL OR (best_ask > 0 AND best_ask <= 1)),
    fill_shares NUMERIC NOT NULL CHECK (fill_shares > 0),
    fill_average_price NUMERIC NOT NULL CHECK (fill_average_price > 0 AND fill_average_price <= 1),
    fill_notional NUMERIC NOT NULL CHECK (fill_notional >= 0),
    fill_fee NUMERIC NOT NULL CHECK (fill_fee >= 0),
    fee_per_share NUMERIC NOT NULL CHECK (fee_per_share >= 0),
    net_edge NUMERIC NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('BUY', 'NO_EDGE', 'DUPLICATE_EVENT')),
    outcome BOOLEAN,
    settled_at TIMESTAMPTZ,
    pnl NUMERIC,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, prediction_id, config_hash),
    CHECK (
        (outcome IS NULL AND settled_at IS NULL AND pnl IS NULL)
        OR (
            outcome IS NOT NULL
            AND settled_at IS NOT NULL
            AND (decision <> 'BUY' OR pnl IS NOT NULL)
        )
    ),
    CHECK (decision = 'BUY' OR pnl IS NULL)
);

CREATE INDEX IF NOT EXISTS shadow_decisions_run_idx
    ON shadow_decisions (run_id, decision);

CREATE INDEX IF NOT EXISTS shadow_decisions_prediction_idx
    ON shadow_decisions (prediction_id);
