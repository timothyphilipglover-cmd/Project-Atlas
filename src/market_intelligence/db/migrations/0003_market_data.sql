-- 0003: market data, provenance, ingest runs, provider status, checkpoints.
-- Observations are append-only: a provider correction is rejected and logged,
-- never silently overwritten, so results stay reproducible.

CREATE TABLE ingest_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    provider        TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    assets_requested INTEGER NOT NULL DEFAULT 0,
    rows_received   INTEGER NOT NULL DEFAULT 0,
    rows_inserted   INTEGER NOT NULL DEFAULT 0,
    rows_duplicate  INTEGER NOT NULL DEFAULT 0,
    rows_rejected   INTEGER NOT NULL DEFAULT 0,
    provenance      TEXT,
    error           TEXT
);

CREATE TABLE observations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id      TEXT NOT NULL REFERENCES assets (asset_id) ON DELETE RESTRICT,
    provider      TEXT NOT NULL,
    interval      TEXT NOT NULL CHECK (interval IN ('1d')),
    session_date  TEXT NOT NULL,            -- exchange-local session date / UTC day for crypto
    period_start  TEXT NOT NULL,            -- UTC
    observed_at   TEXT NOT NULL,            -- UTC time the bar was complete
    open          REAL NOT NULL CHECK (open > 0),
    high          REAL NOT NULL CHECK (high > 0),
    low           REAL NOT NULL CHECK (low > 0),
    close         REAL NOT NULL CHECK (close > 0),
    volume        REAL NOT NULL CHECK (volume >= 0),
    currency      TEXT NOT NULL,
    units         TEXT NOT NULL,
    adjustment    TEXT NOT NULL CHECK (adjustment IN ('none', 'split', 'split_dividend')),
    data_status   TEXT NOT NULL CHECK (data_status IN ('live', 'delayed', 'historical', 'synthetic')),
    is_synthetic  INTEGER NOT NULL CHECK (is_synthetic IN (0, 1)),
    quality_flags TEXT NOT NULL DEFAULT '',
    ingested_at   TEXT NOT NULL,
    ingest_run_id INTEGER REFERENCES ingest_runs (id),
    raw_hash      TEXT NOT NULL,
    UNIQUE (asset_id, provider, interval, session_date),
    CHECK (low <= open AND low <= close AND high >= open AND high >= close),
    CHECK ((data_status = 'synthetic') = (is_synthetic = 1))
);

CREATE INDEX observations_asset_time_idx ON observations (asset_id, interval, session_date);

CREATE TRIGGER observations_no_update BEFORE UPDATE ON observations
BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END;
CREATE TRIGGER observations_no_delete BEFORE DELETE ON observations
BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END;

CREATE TABLE ingest_rejections (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ingest_run_id INTEGER REFERENCES ingest_runs (id),
    asset_id      TEXT NOT NULL,
    provider      TEXT NOT NULL,
    session_date  TEXT,
    reason        TEXT NOT NULL,
    raw           TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE provider_state (
    provider             TEXT PRIMARY KEY,
    status               TEXT NOT NULL,
    note                 TEXT,
    last_attempt_at      TEXT,
    last_success_at      TEXT,
    last_error_at        TEXT,
    last_error           TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    requests_total       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE fetch_checkpoints (
    asset_id          TEXT NOT NULL REFERENCES assets (asset_id),
    provider          TEXT NOT NULL,
    interval          TEXT NOT NULL,
    last_session_date TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (asset_id, provider, interval)
);
