-- Whether the latest routine report sits at least ENGINE_MIN_DROP below the
-- day's high (or the day is over): the engine enters only then. NULL while the
-- event is not priced.
ALTER TABLE engine_event_state ADD COLUMN IF NOT EXISTS high_turned BOOLEAN;
