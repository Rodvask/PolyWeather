-- Share of analog days whose high still rose by 3 °F / 2 °C or more from the
-- same point of the day. The engine opens positions only when it is small:
-- before that the outcome depends on today's weather, not on what was observed.
ALTER TABLE engine_event_state ADD COLUMN IF NOT EXISTS open_tail NUMERIC;
