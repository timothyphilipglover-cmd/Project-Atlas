-- 0007: service state, alerts and alert deduplication state.

CREATE TABLE service_state (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE service_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    trigger     TEXT NOT NULL CHECK (trigger IN ('tick', 'once', 'start')),
    actions_json TEXT,
    status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed', 'interrupted')),
    error       TEXT
);

CREATE TABLE alerts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id       TEXT NOT NULL UNIQUE,          -- stable dedupe key
    kind           TEXT NOT NULL CHECK (kind IN ('state', 'invalidation', 'test')),
    asset_id       TEXT NOT NULL,
    horizon        INTEGER,
    state          TEXT NOT NULL,
    forecast_id    TEXT,
    created_at     TEXT NOT NULL,
    delivered      INTEGER NOT NULL DEFAULT 0,
    suppressed     TEXT,                           -- quiet_hours | disabled | permission | cooldown | duplicate
    error          TEXT,
    payload_json   TEXT NOT NULL,
    is_test        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE alert_state (
    asset_id   TEXT NOT NULL,
    horizon    INTEGER NOT NULL,
    state      TEXT NOT NULL,
    forecast_id TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (asset_id, horizon)
);

CREATE TRIGGER alerts_no_delete BEFORE DELETE ON alerts
BEGIN SELECT RAISE(ABORT, 'alert history is append-only'); END;
