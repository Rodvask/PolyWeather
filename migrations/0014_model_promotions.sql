CREATE TABLE IF NOT EXISTS model_promotions (
    promotion_id BIGSERIAL PRIMARY KEY,
    action TEXT NOT NULL CHECK (action IN ('promote', 'rollback')),
    model_version TEXT NOT NULL REFERENCES model_versions(model_version),
    previous_version TEXT REFERENCES model_versions(model_version),
    reason TEXT NOT NULL,
    scores JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS model_promotions_created_idx
    ON model_promotions (created_at DESC, promotion_id DESC);

CREATE INDEX IF NOT EXISTS model_promotions_version_idx
    ON model_promotions (model_version, created_at DESC);
