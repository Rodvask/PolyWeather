-- The price to buy each side when a prediction was recorded, so entry rules
-- can be replayed on every bracket (scripts/consensus_report.py), not only on
-- the ones the engine bought.
ALTER TABLE engine_predictions ADD COLUMN IF NOT EXISTS yes_ask DOUBLE PRECISION;
ALTER TABLE engine_predictions ADD COLUMN IF NOT EXISTS no_ask DOUBLE PRECISION;
