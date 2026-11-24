-- quote_ticks is append-only and retention filters by reception time. A BRIN
-- index is tiny for time-ordered inserts and lets the pruner skip old blocks.
CREATE INDEX IF NOT EXISTS quote_ticks_received_brin
    ON quote_ticks USING brin (received_at);
