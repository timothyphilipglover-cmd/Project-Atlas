-- 0008: simulated (paper) portfolio and UI settings. No real money, no leverage.

CREATE TABLE sim_account (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    starting_balance REAL NOT NULL CHECK (starting_balance > 0),
    cash             REAL NOT NULL,
    fees_bps         REAL NOT NULL CHECK (fees_bps >= 0),
    spread_bps       REAL NOT NULL CHECK (spread_bps >= 0),
    slippage_bps     REAL NOT NULL CHECK (slippage_bps >= 0),
    benchmark_asset_id TEXT,
    created_at       TEXT NOT NULL,
    core_version     TEXT NOT NULL
);

CREATE TABLE sim_positions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id      TEXT NOT NULL REFERENCES assets (asset_id),
    qty           REAL NOT NULL CHECK (qty > 0),
    entry_session TEXT NOT NULL,
    entry_price   REAL NOT NULL CHECK (entry_price > 0),
    entry_notional REAL NOT NULL,
    entry_fees    REAL NOT NULL,
    opened_at     TEXT NOT NULL,
    decision_as_of TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    exit_session  TEXT,
    exit_price    REAL,
    exit_fees     REAL,
    realized_pnl  REAL,
    closed_at     TEXT,
    forecast_id   TEXT,
    note          TEXT,
    CHECK ((status = 'closed') = (exit_price IS NOT NULL)),
    CHECK ((status = 'closed') = (closed_at IS NOT NULL))
);

CREATE INDEX sim_positions_status_idx ON sim_positions (status, asset_id);

CREATE TABLE sim_trades (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id  INTEGER NOT NULL REFERENCES sim_positions (id),
    kind         TEXT NOT NULL CHECK (kind IN ('entry', 'exit')),
    session      TEXT NOT NULL,
    raw_close    REAL NOT NULL,
    fill_price   REAL NOT NULL,
    qty          REAL NOT NULL,
    fees         REAL NOT NULL,
    spread_cost  REAL NOT NULL,
    slippage_cost REAL NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE sim_equity (
    session_date TEXT PRIMARY KEY,
    cash         REAL NOT NULL,
    positions_value REAL NOT NULL,
    equity       REAL NOT NULL,
    benchmark_close REAL,
    benchmark_equity REAL,
    created_at   TEXT NOT NULL
);

CREATE TABLE app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
