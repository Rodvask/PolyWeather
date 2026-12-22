-- What the entry gate saw (the conservative bounds of the YES probability) and
-- what the blend was made of, so the real rule can be replayed and the ensemble
-- forecast scored on its own (scripts/consensus_report.py). forecast_p is NULL
-- when no fresh forecast was blended; every column is NULL on older rows.
ALTER TABLE engine_predictions ADD COLUMN IF NOT EXISTS p_lcb DOUBLE PRECISION;
ALTER TABLE engine_predictions ADD COLUMN IF NOT EXISTS p_ucb DOUBLE PRECISION;
ALTER TABLE engine_predictions ADD COLUMN IF NOT EXISTS analog_p DOUBLE PRECISION;
ALTER TABLE engine_predictions ADD COLUMN IF NOT EXISTS forecast_p DOUBLE PRECISION;
