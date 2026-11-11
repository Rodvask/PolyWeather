ALTER TABLE forecast_runs RENAME COLUMN raw_hash TO content_hash;

ALTER TABLE forecast_runs
    DROP CONSTRAINT IF EXISTS forecast_runs_station_id_model_fetched_at_raw_hash_key;

ALTER TABLE forecast_runs
    ADD CONSTRAINT forecast_runs_station_model_content_key
    UNIQUE (station_id, model, content_hash);
