-- 0002: append-only audit trail of watchlist changes.

CREATE TABLE asset_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id    TEXT NOT NULL REFERENCES assets (asset_id) ON DELETE RESTRICT,
    event       TEXT NOT NULL CHECK (event IN ('added', 'removed', 'reactivated')),
    actor       TEXT NOT NULL,
    detail      TEXT,
    occurred_at TEXT NOT NULL
);

CREATE INDEX asset_events_asset_idx ON asset_events (asset_id, id);

CREATE TRIGGER asset_events_no_update
BEFORE UPDATE ON asset_events
BEGIN
    SELECT RAISE(ABORT, 'asset_events is append-only');
END;

CREATE TRIGGER asset_events_no_delete
BEFORE DELETE ON asset_events
BEGIN
    SELECT RAISE(ABORT, 'asset_events is append-only');
END;
