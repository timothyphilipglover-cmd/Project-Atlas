"""Asset registry / combined watchlist persistence.

Invariants enforced here (and backstopped by SQL triggers):
- additions require approve=True (explicit user approval, never automatic);
- at most `max_assets` (<= 50) active assets across stocks and crypto;
- removal is a soft delete; re-adding reactivates the same stable asset_id;
- every change is written to the append-only asset_events table.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Mapping

from ..config import HARD_MAX_ASSETS
from ..db.connection import write_transaction
from ..errors import (
    ApprovalRequired,
    AssetNotFound,
    DuplicateAssetError,
    WatchlistLimitError,
)
from .symbols import AssetKey, validate_name, validate_provider_symbol


@dataclass(frozen=True)
class AssetSpec:
    """An asset the user has asked to add (not yet validated)."""

    asset_class: str
    venue: str
    symbol: str
    quote_currency: str
    name: str | None = None
    source: str = "user"
    provider_symbols: Mapping[str, str] = field(default_factory=dict)

    @property
    def key(self) -> AssetKey:
        return AssetKey.parse(self.asset_class, self.venue, self.symbol, self.quote_currency)


@dataclass(frozen=True)
class Asset:
    asset_id: str
    asset_class: str
    venue: str
    symbol: str
    quote_currency: str
    name: str | None
    status: str
    source: str
    approved_at: str
    created_at: str
    updated_at: str
    removed_at: str | None
    provider_symbols: dict[str, str]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class AddResult:
    action: str  # added | reactivated | unchanged
    asset: Asset


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AssetRepository:
    def __init__(self, conn: sqlite3.Connection, max_assets: int = HARD_MAX_ASSETS, actor: str = "user"):
        if not 1 <= max_assets <= HARD_MAX_ASSETS:
            raise ValueError(f"max_assets must be between 1 and {HARD_MAX_ASSETS}")
        self.conn = conn
        self.max_assets = max_assets
        self.actor = actor

    # -- reads -----------------------------------------------------------------

    def count_active(self) -> int:
        return self.conn.execute("SELECT count(*) FROM assets WHERE status='active'").fetchone()[0]

    def get(self, asset_id: str) -> Asset:
        key = AssetKey.from_id(asset_id)
        row = self.conn.execute("SELECT * FROM assets WHERE asset_id=?", (key.asset_id,)).fetchone()
        if row is None:
            raise AssetNotFound(f"no asset {key.asset_id}")
        return self._to_asset(row)

    def list(self, asset_class: str | None = None, include_removed: bool = False) -> list[Asset]:
        sql = "SELECT * FROM assets WHERE 1=1"
        params: list = []
        if not include_removed:
            sql += " AND status='active'"
        if asset_class is not None:
            sql += " AND asset_class=?"
            params.append(asset_class.strip().lower())
        sql += " ORDER BY asset_class, symbol, venue, quote_currency"
        return [self._to_asset(r) for r in self.conn.execute(sql, params)]

    # -- writes ----------------------------------------------------------------

    def add(self, spec: AssetSpec, *, approve: bool) -> AddResult:
        """Add one asset. Raises DuplicateAssetError if it is already active."""
        _require_approval(approve)
        key, name, mappings = _validate(spec)
        with write_transaction(self.conn):
            return self._add_in_tx(key, name, spec.source, mappings, on_active="error")

    def add_many(self, specs: Iterable[AssetSpec], *, approve: bool) -> list[AddResult]:
        """Add several assets atomically: either all succeed or none are written.
        Assets that are already active are reported as 'unchanged'."""
        _require_approval(approve)
        validated = [(_validate(s), s.source) for s in specs]
        with write_transaction(self.conn):
            return [
                self._add_in_tx(key, name, source, mappings, on_active="skip")
                for (key, name, mappings), source in validated
            ]

    def remove(self, asset_id: str) -> Asset:
        key = AssetKey.from_id(asset_id)
        with write_transaction(self.conn):
            row = self.conn.execute(
                "SELECT status FROM assets WHERE asset_id=?", (key.asset_id,)
            ).fetchone()
            if row is None or row["status"] != "active":
                raise AssetNotFound(f"{key.asset_id} is not on the watchlist")
            now = _now()
            self.conn.execute(
                "UPDATE assets SET status='removed', removed_at=?, updated_at=? WHERE asset_id=?",
                (now, now, key.asset_id),
            )
            self._event(key.asset_id, "removed", now)
        return self.get(key.asset_id)

    # -- internals -------------------------------------------------------------

    def _add_in_tx(self, key: AssetKey, name, source, mappings, on_active: str) -> AddResult:
        row = self.conn.execute(
            "SELECT status FROM assets WHERE asset_id=?", (key.asset_id,)
        ).fetchone()
        if row is not None and row["status"] == "active":
            if on_active == "skip":
                return AddResult("unchanged", self.get(key.asset_id))
            raise DuplicateAssetError(f"{key.asset_id} is already on the watchlist")

        active = self.count_active()
        if active >= self.max_assets:
            raise WatchlistLimitError(
                f"watchlist is full ({active}/{self.max_assets} active assets across stocks and "
                "crypto); remove an asset first"
            )

        now = _now()
        try:
            if row is None:
                self.conn.execute(
                    "INSERT INTO assets (asset_id, asset_class, venue, symbol, quote_currency, name,"
                    " status, source, approved_at, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,'active',?,?,?,?)",
                    (key.asset_id, key.asset_class, key.venue, key.symbol, key.quote_currency,
                     name, source, now, now, now),
                )
                action = "added"
            else:
                self.conn.execute(
                    "UPDATE assets SET status='active', removed_at=NULL, approved_at=?,"
                    " updated_at=?, name=COALESCE(?, name) WHERE asset_id=?",
                    (now, now, name, key.asset_id),
                )
                action = "reactivated"
            for provider, provider_symbol in mappings.items():
                self.conn.execute(
                    "INSERT INTO asset_provider_symbols (asset_id, provider, provider_symbol, created_at)"
                    " VALUES (?,?,?,?) ON CONFLICT (asset_id, provider)"
                    " DO UPDATE SET provider_symbol=excluded.provider_symbol",
                    (key.asset_id, provider, provider_symbol, now),
                )
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if "watchlist_limit" in msg:
                raise WatchlistLimitError(msg) from exc
            if "asset_provider_symbols" in msg:
                raise DuplicateAssetError(
                    f"provider symbol already mapped to another asset ({', '.join(mappings)}): {msg}"
                ) from exc
            raise
        self._event(key.asset_id, action, now)
        return AddResult(action, self.get(key.asset_id))

    def _event(self, asset_id: str, event: str, when: str) -> None:
        self.conn.execute(
            "INSERT INTO asset_events (asset_id, event, actor, occurred_at) VALUES (?,?,?,?)",
            (asset_id, event, self.actor, when),
        )

    def _to_asset(self, row: sqlite3.Row) -> Asset:
        mappings = {
            r["provider"]: r["provider_symbol"]
            for r in self.conn.execute(
                "SELECT provider, provider_symbol FROM asset_provider_symbols WHERE asset_id=?"
                " ORDER BY provider",
                (row["asset_id"],),
            )
        }
        return Asset(**{k: row[k] for k in row.keys()}, provider_symbols=mappings)


def _require_approval(approve: object) -> None:
    # Strictly `True`: truthy values like "yes" or 1 are not explicit approval.
    if approve is not True:
        raise ApprovalRequired(
            "adding assets requires explicit user approval (approve=True / --approve)"
        )


def _validate(spec: AssetSpec):
    key = spec.key
    name = validate_name(spec.name)
    if spec.source not in ("user", "fixture"):
        raise ValueError(f"unknown source {spec.source!r}")
    mappings = dict(validate_provider_symbol(p, s) for p, s in spec.provider_symbols.items())
    return key, name, mappings
