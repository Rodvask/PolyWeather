-- Retention and G1 liveness both use reception time, not venue event time.
CREATE INDEX IF NOT EXISTS wss_book_updates_received_idx
    ON wss_book_updates (received_at);
