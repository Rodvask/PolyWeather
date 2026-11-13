ALTER TABLE shadow_decisions
    ADD COLUMN IF NOT EXISTS drift_multiplier DOUBLE PRECISION
        CHECK (
            drift_multiplier IS NULL
            OR (drift_multiplier >= 0.0 AND drift_multiplier <= 1.0)
        ),
    ADD COLUMN IF NOT EXISTS drift_reason TEXT;
