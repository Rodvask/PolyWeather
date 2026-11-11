ALTER TABLE settlement_labels
    ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;

ALTER TABLE settlement_labels
    DROP CONSTRAINT IF EXISTS settlement_labels_station_id_date_local_statistic_source_in_key;

ALTER TABLE settlement_labels
    ADD CONSTRAINT settlement_labels_revision_key
    UNIQUE (station_id, date_local, statistic, source, input_source, parser_version, revision);

CREATE INDEX IF NOT EXISTS settlement_labels_latest_idx
    ON settlement_labels (
        station_id, date_local, statistic, source, input_source,
        parser_version, revision DESC
    );
