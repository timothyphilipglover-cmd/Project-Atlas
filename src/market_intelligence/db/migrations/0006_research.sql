-- 0006: research module outputs, trader research imports, optional-AI queue/budget.

CREATE TABLE research_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    module      TEXT NOT NULL,
    asset_id    TEXT NOT NULL,
    as_of       TEXT NOT NULL,
    horizon     INTEGER,
    status      TEXT NOT NULL CHECK (status IN ('ok', 'insufficient', 'unavailable', 'inactive')),
    direction   TEXT CHECK (direction IS NULL OR direction IN ('bullish', 'bearish', 'neutral', 'unknown')),
    payload_json TEXT NOT NULL,
    untrusted   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX research_notes_asset_idx ON research_notes (asset_id, module, as_of);

CREATE TABLE trader_imports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trader_id   TEXT NOT NULL,
    source      TEXT NOT NULL,
    file_name   TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    rows_read   INTEGER NOT NULL,
    rows_accepted INTEGER NOT NULL,
    rows_rejected INTEGER NOT NULL,
    note        TEXT
);

CREATE TABLE trader_trades (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id   INTEGER NOT NULL REFERENCES trader_imports (id),
    trader_id   TEXT NOT NULL,
    asset_id    TEXT NOT NULL,
    side        TEXT NOT NULL CHECK (side IN ('long', 'short')),
    opened_at   TEXT NOT NULL,
    closed_at   TEXT,
    entry_price REAL,
    exit_price  REAL,
    realized_return REAL,
    holding_days REAL,
    flags       TEXT NOT NULL DEFAULT '',
    UNIQUE (trader_id, asset_id, side, opened_at, entry_price)
);
CREATE INDEX trader_trades_idx ON trader_trades (trader_id, opened_at);

CREATE TABLE trader_studies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trader_id   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    feature_status TEXT NOT NULL CHECK (feature_status IN ('inactive', 'validated')),
    note        TEXT
);

CREATE TABLE ai_jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    provider    TEXT NOT NULL CHECK (provider IN ('ollama', 'claude')),
    asset_id    TEXT NOT NULL,
    horizon     INTEGER NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'rejected', 'failed', 'skipped')),
    requested_at TEXT NOT NULL,
    finished_at TEXT,
    input_bytes INTEGER,
    output_json TEXT,
    error       TEXT
);
CREATE INDEX ai_jobs_status_idx ON ai_jobs (status, requested_at);

CREATE TABLE ai_usage (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    provider    TEXT NOT NULL,
    day         TEXT NOT NULL,
    calls       INTEGER NOT NULL DEFAULT 0,
    units       REAL NOT NULL DEFAULT 0,
    UNIQUE (provider, day)
);
