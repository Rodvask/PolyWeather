CREATE TABLE IF NOT EXISTS forecast_runs (
    run_id BIGSERIAL PRIMARY KEY,
    station_id TEXT NOT NULL,
    model TEXT NOT NULL,
    run_time TIMESTAMPTZ,
    fetched_at TIMESTAMPTZ NOT NULL,
    latitude NUMERIC,
    longitude NUMERIC,
    elevation NUMERIC,
    source TEXT NOT NULL,
    raw JSONB NOT NULL,
    raw_hash TEXT NOT NULL,
    UNIQUE (station_id, model, fetched_at, raw_hash)
);

CREATE INDEX IF NOT EXISTS forecast_runs_station_fetched_idx
    ON forecast_runs (station_id, fetched_at DESC);

CREATE TABLE IF NOT EXISTS forecast_values (
    run_id BIGINT NOT NULL REFERENCES forecast_runs (run_id) ON DELETE CASCADE,
    variable TEXT NOT NULL,
    member TEXT NOT NULL,
    valid_time TIMESTAMPTZ NOT NULL,
    value NUMERIC NOT NULL,
    unit TEXT NOT NULL,
    PRIMARY KEY (run_id, variable, member, valid_time)
);

CREATE INDEX IF NOT EXISTS forecast_values_valid_idx
    ON forecast_values (variable, valid_time DESC);
