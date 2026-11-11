CREATE TABLE IF NOT EXISTS settlement_labels (
    label_id BIGSERIAL PRIMARY KEY,
    station_id TEXT NOT NULL,
    date_local DATE NOT NULL,
    statistic TEXT NOT NULL,
    source TEXT NOT NULL,
    input_source TEXT NOT NULL,
    value NUMERIC NOT NULL,
    unit TEXT NOT NULL,
    bracket TEXT NOT NULL,
    report_count INTEGER NOT NULL,
    routine_report_count INTEGER NOT NULL,
    parser_version TEXT NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (station_id, date_local, statistic, source, input_source, parser_version)
);

CREATE INDEX IF NOT EXISTS settlement_labels_date_idx
    ON settlement_labels (date_local, station_id);
