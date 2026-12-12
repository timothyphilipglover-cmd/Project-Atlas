-- 0013: Atlas watchlist groups, instrument identity, personal allocation and the
-- Atlas-selected group's history.
--
-- Two separate groups share the hard 50-instrument cap:
--   personal: the owner's assets (max 40). Never changed automatically.
--   atlas:    assets Atlas discovers and selects (max 10), with a complete history.
-- Existing rows become 'personal' (they were all added by the owner or as fixtures).

ALTER TABLE assets ADD COLUMN watch_group TEXT NOT NULL DEFAULT 'personal'
    CHECK (watch_group IN ('personal', 'atlas'));

-- What the instrument actually is. A perpetual future that tracks a share price is not
-- the share; a pre-IPO market on a private company is not a listed stock.
ALTER TABLE assets ADD COLUMN instrument_type TEXT NOT NULL DEFAULT 'unspecified'
    CHECK (instrument_type IN ('unspecified', 'stock', 'etf', 'crypto_spot', 'crypto_perp',
                               'equity_perp', 'etf_perp', 'index_perp', 'commodity_perp',
                               'fx_perp', 'pre_ipo_perp', 'other_perp'));

-- Free-text description of the underlying, with its source, e.g.
-- "Anthropic (private company; pre-IPO market) — source: ...". NULL = not verified.
ALTER TABLE assets ADD COLUMN underlying TEXT CHECK (underlying IS NULL OR length(underlying) <= 300);

UPDATE assets SET instrument_type = CASE asset_class WHEN 'stock' THEN 'stock' ELSE 'crypto_spot' END
 WHERE instrument_type = 'unspecified';

CREATE INDEX assets_group_idx ON assets (status, watch_group);

CREATE TRIGGER assets_group_cap_on_insert
BEFORE INSERT ON assets
WHEN NEW.status = 'active' AND (
     (NEW.watch_group = 'personal'
      AND (SELECT count(*) FROM assets WHERE status = 'active' AND watch_group = 'personal') >= 40)
  OR (NEW.watch_group = 'atlas'
      AND (SELECT count(*) FROM assets WHERE status = 'active' AND watch_group = 'atlas') >= 10))
BEGIN
    SELECT RAISE(ABORT, 'group_limit: at most 40 personal and 10 Atlas-selected active assets');
END;

CREATE TRIGGER assets_group_cap_on_update
BEFORE UPDATE OF status, watch_group ON assets
WHEN NEW.status = 'active'
 AND (OLD.status <> 'active' OR NEW.watch_group IS NOT OLD.watch_group)
 AND ((NEW.watch_group = 'personal'
       AND (SELECT count(*) FROM assets WHERE status = 'active' AND watch_group = 'personal') >= 40)
   OR (NEW.watch_group = 'atlas'
       AND (SELECT count(*) FROM assets WHERE status = 'active' AND watch_group = 'atlas') >= 10))
BEGIN
    SELECT RAISE(ABORT, 'group_limit: at most 40 personal and 10 Atlas-selected active assets');
END;

-- The owner's supplied list and how each entry was resolved to an exact instrument.
-- A proposal becomes final only when the owner confirms it (confirmed_at).
CREATE TABLE personal_allocation (
    entry            TEXT PRIMARY KEY,          -- as supplied by the owner (upper-case)
    position         INTEGER NOT NULL,          -- order in the owner's list
    status           TEXT NOT NULL CHECK (status IN ('resolved', 'alias', 'ambiguous',
                                                     'unresolved', 'unsupported', 'removed')),
    asset_id         TEXT,                      -- proposed or confirmed canonical instrument
    alias_of         TEXT,                      -- entry this one duplicates (status 'alias')
    provider         TEXT,
    provider_symbol  TEXT,
    instrument_type  TEXT,
    underlying       TEXT,
    note             TEXT NOT NULL,
    evidence_json    TEXT NOT NULL,             -- provider metadata used, with timestamps
    candidates_json  TEXT NOT NULL,             -- alternatives the owner may choose instead
    resolved_at      TEXT NOT NULL,
    confirmed_at     TEXT,
    confirmed_by     TEXT,
    CHECK ((status = 'alias') = (alias_of IS NOT NULL))
);

CREATE TABLE allocation_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entry       TEXT NOT NULL,
    event       TEXT NOT NULL,                  -- resolved | confirmed | changed | removed | added
    detail      TEXT,
    actor       TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);
CREATE TRIGGER allocation_events_no_update BEFORE UPDATE ON allocation_events
BEGIN SELECT RAISE(ABORT, 'allocation_events is append-only'); END;
CREATE TRIGGER allocation_events_no_delete BEFORE DELETE ON allocation_events
BEGIN SELECT RAISE(ABORT, 'allocation_events is append-only'); END;

-- Atlas-selected group: every discovery run, its documented rules and parameters, and the
-- reason for each selection, retention, replacement and rejection. Items are immutable.
CREATE TABLE atlas_selection_runs (
    run_id         TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    as_of          TEXT NOT NULL,
    rules_version  TEXT NOT NULL,
    params_json    TEXT NOT NULL,
    universe       INTEGER NOT NULL,
    eligible       INTEGER NOT NULL,
    selected       INTEGER NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('proposed', 'applied', 'rejected', 'superseded', 'failed')),
    limitation     TEXT,
    applied_at     TEXT,
    applied_by     TEXT
);

CREATE TABLE atlas_selection_items (
    run_id           TEXT NOT NULL REFERENCES atlas_selection_runs (run_id),
    asset_id         TEXT NOT NULL,
    provider         TEXT NOT NULL,
    provider_symbol  TEXT NOT NULL,
    instrument_type  TEXT NOT NULL,
    rank             INTEGER,
    eligible         INTEGER NOT NULL CHECK (eligible IN (0, 1)),
    score            REAL,
    components_json  TEXT NOT NULL,
    decision         TEXT NOT NULL CHECK (decision IN ('add', 'keep', 'drop', 'candidate', 'ineligible')),
    reason           TEXT NOT NULL,
    PRIMARY KEY (run_id, asset_id)
);
CREATE TRIGGER atlas_items_no_update BEFORE UPDATE ON atlas_selection_items
BEGIN SELECT RAISE(ABORT, 'atlas_selection_items are immutable'); END;
CREATE TRIGGER atlas_items_no_delete BEFORE DELETE ON atlas_selection_items
BEGIN SELECT RAISE(ABORT, 'atlas_selection_items are immutable'); END;

-- Per-asset alert controls (global controls live in service_state / config).
CREATE TABLE alert_asset_settings (
    asset_id    TEXT PRIMARY KEY REFERENCES assets (asset_id),
    muted       INTEGER NOT NULL CHECK (muted IN (0, 1)),
    updated_at  TEXT NOT NULL
);

-- Latest live reference quote per asset (e.g. Hyperliquid mark price). Shown beside the
-- daily research bars with its own timestamp; never used as a research input.
CREATE TABLE quotes_latest (
    asset_id     TEXT PRIMARY KEY REFERENCES assets (asset_id),
    provider     TEXT NOT NULL,
    price        REAL NOT NULL CHECK (price > 0),
    reference    REAL,
    kind         TEXT NOT NULL,                 -- mark | last
    observed_at  TEXT NOT NULL,                 -- provider time of the quote (UTC)
    fetched_at   TEXT NOT NULL,
    detail_json  TEXT NOT NULL DEFAULT '{}'
);
