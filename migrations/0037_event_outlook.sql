-- Quantiles of the final daily high in the ladder unit ({"p10", "p50", "p90"}):
-- the running maximum plus the analog rise quantiles; NULL while not priced.
ALTER TABLE engine_event_state ADD COLUMN IF NOT EXISTS outlook JSONB;
-- When the ladder stops being uncertain: the end of the local target day, never
-- before the earliest Gamma market endDate (a nominal noon UTC of that date).
ALTER TABLE engine_event_state ADD COLUMN IF NOT EXISTS closes_at TIMESTAMPTZ;
