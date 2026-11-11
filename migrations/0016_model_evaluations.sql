CREATE TABLE IF NOT EXISTS model_evaluations (
    evaluation_id BIGSERIAL PRIMARY KEY,
    model_version TEXT NOT NULL REFERENCES model_versions(model_version),
    window_start DATE NOT NULL,
    window_end DATE NOT NULL,
    n_ladders INTEGER NOT NULL CHECK (n_ladders >= 0),
    n_brackets INTEGER NOT NULL CHECK (n_brackets >= 0),
    brier DOUBLE PRECISION NOT NULL,
    logloss DOUBLE PRECISION NOT NULL,
    top1 DOUBLE PRECISION NOT NULL CHECK (top1 >= 0 AND top1 <= 1),
    is_best BOOLEAN NOT NULL,
    promote BOOLEAN NOT NULL,
    current_champion TEXT,
    reason TEXT NOT NULL,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (window_start <= window_end),
    UNIQUE (model_version, window_start, window_end, evaluated_at)
);

CREATE INDEX IF NOT EXISTS model_evaluations_lookup_idx
    ON model_evaluations (model_version, evaluated_at DESC);
