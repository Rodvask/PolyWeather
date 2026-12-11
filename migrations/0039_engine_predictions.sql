-- Model probability next to the market-implied one, per bracket and 30-minute
-- slot, with the resolution once known. The engine trades only while the model
-- beats the market on these (engine/skill.py).
CREATE TABLE IF NOT EXISTS engine_predictions (
    market_id   TEXT NOT NULL,
    slot        TIMESTAMPTZ NOT NULL,
    event_id    TEXT NOT NULL,
    target_date DATE NOT NULL,
    p           DOUBLE PRECISION NOT NULL,
    market_p    DOUBLE PRECISION NOT NULL,
    tradable    BOOLEAN NOT NULL,
    outcome     BOOLEAN,
    PRIMARY KEY (market_id, slot)
);
CREATE INDEX IF NOT EXISTS engine_predictions_unresolved
    ON engine_predictions (market_id) WHERE outcome IS NULL;
CREATE INDEX IF NOT EXISTS engine_predictions_slot ON engine_predictions (slot);

-- The skill measured at the start of each cycle (Skill.public()).
ALTER TABLE engine_cycles ADD COLUMN IF NOT EXISTS skill JSONB;
