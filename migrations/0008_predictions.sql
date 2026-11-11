CREATE TABLE IF NOT EXISTS prediction_runs (
    run_id BIGSERIAL PRIMARY KEY,
    as_of TIMESTAMPTZ NOT NULL,
    data_cutoff DATE NOT NULL,
    target_date DATE NOT NULL,
    model TEXT NOT NULL,
    model_version TEXT NOT NULL,
    lead_days SMALLINT NOT NULL CHECK (lead_days > 0),
    min_samples INTEGER NOT NULL CHECK (min_samples > 0),
    confidence NUMERIC(6, 5) NOT NULL CHECK (confidence > 0 AND confidence < 1),
    config_hash TEXT NOT NULL,
    config JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (data_cutoff < target_date),
    UNIQUE (as_of, target_date, model, model_version, lead_days, data_cutoff, config_hash)
);

CREATE INDEX IF NOT EXISTS prediction_runs_target_idx
    ON prediction_runs (target_date, model_version, model);

CREATE TABLE IF NOT EXISTS bracket_predictions (
    prediction_id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES prediction_runs (run_id) ON DELETE CASCADE,
    station_id TEXT NOT NULL,
    statistic TEXT NOT NULL,
    event_id TEXT,
    event_slug TEXT,
    market_id TEXT NOT NULL,
    condition_id TEXT,
    yes_token TEXT,
    bracket_label TEXT NOT NULL,
    bracket_kind TEXT NOT NULL,
    bracket_low NUMERIC,
    bracket_high NUMERIC,
    bracket_unit TEXT NOT NULL,
    forecast_f NUMERIC NOT NULL,
    probability NUMERIC NOT NULL CHECK (probability >= 0 AND probability <= 1),
    probability_lcb NUMERIC NOT NULL CHECK (probability_lcb >= 0 AND probability_lcb <= 1),
    market_price NUMERIC CHECK (
        market_price IS NULL OR (market_price >= 0 AND market_price <= 1)
    ),
    market_price_source TEXT,
    edge NUMERIC,
    edge_lcb NUMERIC,
    features_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, station_id, statistic, market_id, bracket_label)
);

CREATE INDEX IF NOT EXISTS bracket_predictions_lookup_idx
    ON bracket_predictions (station_id, statistic, run_id);
