CREATE TABLE IF NOT EXISTS drift_reports (
    report_id BIGSERIAL PRIMARY KEY,
    report_hash TEXT NOT NULL UNIQUE,
    generated_at TIMESTAMPTZ NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    complete BOOLEAN NOT NULL,
    filters JSONB NOT NULL,
    windows JSONB NOT NULL,
    thresholds JSONB NOT NULL,
    summary JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (start_date <= end_date)
);

CREATE INDEX IF NOT EXISTS drift_reports_lookup_idx
    ON drift_reports (complete, end_date DESC, generated_at DESC);

CREATE TABLE IF NOT EXISTS drift_scopes (
    scope_id BIGSERIAL PRIMARY KEY,
    report_id BIGINT NOT NULL REFERENCES drift_reports(report_id) ON DELETE CASCADE,
    station_id TEXT NOT NULL,
    model TEXT NOT NULL,
    lead_days SMALLINT NOT NULL CHECK (lead_days >= 1),
    statistic TEXT NOT NULL,
    status TEXT NOT NULL,
    risk_multiplier DOUBLE PRECISION NOT NULL
        CHECK (risk_multiplier >= 0.0 AND risk_multiplier <= 1.0),
    reason TEXT NOT NULL,
    recent JSONB NOT NULL,
    reference JSONB NOT NULL,
    mae_ratio DOUBLE PRECISION,
    mae_delta_f DOUBLE PRECISION,
    bias_shift_f DOUBLE PRECISION,
    bias_worsening_f DOUBLE PRECISION,
    UNIQUE (report_id, station_id, model, lead_days, statistic)
);

CREATE INDEX IF NOT EXISTS drift_scopes_lookup_idx
    ON drift_scopes (station_id, model, lead_days, statistic);
