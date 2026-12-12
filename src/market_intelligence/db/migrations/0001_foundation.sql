-- 0001: asset registry and provider symbol mapping.
-- Stable identifier: asset_class:VENUE:SYMBOL:QUOTE (e.g. stock:XNAS:AAPL:USD).
-- Rows are never deleted; removal sets status='removed' so history stays intact.

CREATE TABLE assets (
    asset_id        TEXT PRIMARY KEY,
    asset_class     TEXT NOT NULL CHECK (asset_class IN ('stock', 'crypto')),
    venue           TEXT NOT NULL CHECK (length(venue) BETWEEN 2 AND 12),
    symbol          TEXT NOT NULL CHECK (length(symbol) BETWEEN 1 AND 12),
    quote_currency  TEXT NOT NULL CHECK (length(quote_currency) BETWEEN 3 AND 5),
    name            TEXT CHECK (name IS NULL OR length(name) <= 120),
    status          TEXT NOT NULL CHECK (status IN ('active', 'removed')),
    source          TEXT NOT NULL CHECK (source IN ('user', 'fixture')),
    approved_at     TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    removed_at      TEXT,
    UNIQUE (asset_class, venue, symbol, quote_currency),
    CHECK (asset_id = asset_class || ':' || venue || ':' || symbol || ':' || quote_currency),
    CHECK ((status = 'removed') = (removed_at IS NOT NULL))
);

CREATE INDEX assets_status_idx ON assets (status, asset_class);

-- Maps a stable asset to each provider's own symbol (e.g. fixture -> 'AAPL.US').
CREATE TABLE asset_provider_symbols (
    asset_id        TEXT NOT NULL REFERENCES assets (asset_id) ON DELETE RESTRICT,
    provider        TEXT NOT NULL,
    provider_symbol TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (asset_id, provider),
    UNIQUE (provider, provider_symbol)
);

-- Identifier columns are immutable once written.
CREATE TRIGGER assets_identity_immutable
BEFORE UPDATE OF asset_id, asset_class, venue, symbol, quote_currency ON assets
WHEN NEW.asset_id IS NOT OLD.asset_id
  OR NEW.asset_class IS NOT OLD.asset_class
  OR NEW.venue IS NOT OLD.venue
  OR NEW.symbol IS NOT OLD.symbol
  OR NEW.quote_currency IS NOT OLD.quote_currency
BEGIN
    SELECT RAISE(ABORT, 'asset identifier columns are immutable');
END;

-- Backstop for the hard 50-asset cap. The repository also enforces the
-- (possibly lower) configured limit inside a BEGIN IMMEDIATE transaction.
CREATE TRIGGER assets_cap_on_insert
BEFORE INSERT ON assets
WHEN NEW.status = 'active'
 AND (SELECT count(*) FROM assets WHERE status = 'active') >= 50
BEGIN
    SELECT RAISE(ABORT, 'watchlist_limit: at most 50 active assets');
END;

CREATE TRIGGER assets_cap_on_reactivate
BEFORE UPDATE OF status ON assets
WHEN NEW.status = 'active' AND OLD.status <> 'active'
 AND (SELECT count(*) FROM assets WHERE status = 'active') >= 50
BEGIN
    SELECT RAISE(ABORT, 'watchlist_limit: at most 50 active assets');
END;
