-- Distinguish a full L2 snapshot from an incremental delta. NULL marks rows
-- written before this column existed; new writes always set true or false.
ALTER TABLE wss_book_updates
    ADD COLUMN IF NOT EXISTS is_snapshot BOOLEAN;

COMMENT ON COLUMN wss_book_updates.is_snapshot IS
    'true for a full book snapshot, false for a delta, NULL for legacy rows';
