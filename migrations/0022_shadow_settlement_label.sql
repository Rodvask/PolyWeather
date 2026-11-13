ALTER TABLE shadow_decisions
    ADD COLUMN IF NOT EXISTS settlement_label_id BIGINT;

CREATE INDEX IF NOT EXISTS shadow_decisions_settlement_label_idx
    ON shadow_decisions (settlement_label_id)
    WHERE settlement_label_id IS NOT NULL;
