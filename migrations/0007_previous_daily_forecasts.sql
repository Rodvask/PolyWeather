CREATE TABLE IF NOT EXISTS previous_daily_forecasts (
    id BIGSERIAL PRIMARY KEY,
    station_id TEXT NOT NULL,
    model TEXT NOT NULL,
    lead_days SMALLINT NOT NULL,
    date_local DATE NOT NULL,
    statistic TEXT NOT NULL,
    value NUMERIC NOT NULL,
    unit TEXT NOT NULL,
    hour_count SMALLINT NOT NULL,
    source TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    UNIQUE (station_id, model, lead_days, date_local, statistic)
);

CREATE INDEX IF NOT EXISTS previous_daily_forecasts_date_idx
    ON previous_daily_forecasts (date_local, station_id, model);
