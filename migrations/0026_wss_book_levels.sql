-- Persist the actual L2 delta levels for research. The parent row remains the
-- event/heartbeat record; legacy rows have NULL levels.
ALTER TABLE wss_book_updates
    ADD COLUMN IF NOT EXISTS levels JSONB;

COMMENT ON COLUMN wss_book_updates.levels IS
    'array of {action, side, price, size, order_id}; NULL for legacy rows';
