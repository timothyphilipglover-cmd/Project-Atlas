"""Asset registry / combined watchlist persistence.

Invariants enforced here (and backstopped by SQL triggers):
- additions require approve=True (explicit approval: the owner's, or for the Atlas group
  only, the owner's standing opt-in recorded in app settings; see atlas/selection.py);
- at most `max_assets` (<= 50) active assets across stocks and crypto, split into two
  groups: at most 40 'personal' (owner-controlled) and 10 'atlas' (Atlas-selected);
- the Atlas actor can never add, change or remove a personal asset;
- removal is a soft delete; re-adding reactivates the same stable asset_id;
- every change is written to the append-only asset_events table.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Mapping

from ..config import HARD_MAX_ASSETS

GROUPS = ("personal", "atlas")
GROUP_CAPS = {"personal": 40, "atlas": 10}
INSTRUMENT_TYPES = ("unspecified", "stock", "etf", "crypto_spot", "crypto_perp", "equity_perp", "etf_perp",
                    "index_perp", "commodity_perp", "fx_perp", "pre_ipo_perp", "other_perp")
ATLAS_ACTOR = "atlas-selector"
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
    watch_group: str = "personal"
    instrument_type: str | None = None  # None: inferred from asset_class
    underlying: str | None = None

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
    watch_group: str
    instrument_type: str
    underlying: str | None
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

    def count_active(self, group: str | None = None) -> int:
        if group is None:
            return self.conn.execute("SELECT count(*) FROM assets WHERE status='active'").fetchone()[0]
        return self.conn.execute("SELECT count(*) FROM assets WHERE status='active' AND watch_group=?",
                                 (_group(group),)).fetchone()[0]

    def get(self, asset_id: str) -> Asset:
        key = AssetKey.from_id(asset_id)
        row = self.conn.execute("SELECT * FROM assets WHERE asset_id=?", (key.asset_id,)).fetchone()
        if row is None:
            raise AssetNotFound(f"no asset {key.asset_id}")
        return self._to_asset(row)

    def list(self, asset_class: str | None = None, include_removed: bool = False,
             group: str | None = None) -> list[Asset]:
        sql = "SELECT * FROM assets WHERE 1=1"
        params: list = []
        if not include_removed:
            sql += " AND status='active'"
        if group is not None:
            sql += " AND watch_group=?"
            params.append(_group(group))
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
        self._guard_group(spec.watch_group)
        with write_transaction(self.conn):
            return self._add_in_tx(key, name, spec.source, mappings, on_active="error", spec=spec)

    def add_many(self, specs: Iterable[AssetSpec], *, approve: bool) -> list[AddResult]:
        """Add several assets atomically: either all succeed or none are written.
        Assets that are already active are reported as 'unchanged'."""
        _require_approval(approve)
        specs = list(specs)
        validated = [(_validate(s), s) for s in specs]
        for s in specs:
            self._guard_group(s.watch_group)
        with write_transaction(self.conn):
            return [
                self._add_in_tx(key, name, spec.source, mappings, on_active="skip", spec=spec)
                for (key, name, mappings), spec in validated
            ]

    def remove(self, asset_id: str, detail: str | None = None) -> Asset:
        key = AssetKey.from_id(asset_id)
        with write_transaction(self.conn):
            row = self.conn.execute(
                "SELECT status, watch_group FROM assets WHERE asset_id=?", (key.asset_id,)
            ).fetchone()
            if row is None or row["status"] != "active":
                raise AssetNotFound(f"{key.asset_id} is not on the watchlist")
            self._guard_group(row["watch_group"])
            now = _now()
            self.conn.execute(
                "UPDATE assets SET status='removed', removed_at=?, updated_at=? WHERE asset_id=?",
                (now, now, key.asset_id),
            )
            self._event(key.asset_id, "removed", now, detail)
        return self.get(key.asset_id)

    def set_identity(self, asset_id: str, instrument_type: str, underlying: str | None) -> Asset:
        """Update the descriptive instrument fields (never the identifier columns)."""
        key = AssetKey.from_id(asset_id)
        if instrument_type not in INSTRUMENT_TYPES:
            raise ValueError(f"unknown instrument_type {instrument_type!r}")
        with write_transaction(self.conn):
            row = self.conn.execute("SELECT watch_group FROM assets WHERE asset_id=?", (key.asset_id,)).fetchone()
            if row is None:
                raise AssetNotFound(f"no asset {key.asset_id}")
            self._guard_group(row["watch_group"])
            self.conn.execute("UPDATE assets SET instrument_type=?, underlying=?, updated_at=? WHERE asset_id=?",
                              (instrument_type, _underlying(underlying), _now(), key.asset_id))
        return self.get(key.asset_id)

    def _guard_group(self, group: str) -> None:
        """The Atlas selector may only touch the Atlas group; personal assets stay under the
        owner's control."""
        _group(group)
        if self.actor == ATLAS_ACTOR and group != "atlas":
            raise ApprovalRequired("Atlas never adds, changes or removes personal assets")

    # -- internals -------------------------------------------------------------

    def _add_in_tx(self, key: AssetKey, name, source, mappings, on_active: str,
                   spec: AssetSpec | None = None) -> AddResult:
        group = spec.watch_group if spec else "personal"
        itype = (spec.instrument_type if spec and spec.instrument_type else
                 ("stock" if key.asset_class == "stock" else "crypto_spot"))
        underlying = _underlying(spec.underlying if spec else None)
        row = self.conn.execute(
            "SELECT status, watch_group FROM assets WHERE asset_id=?", (key.asset_id,)
        ).fetchone()
        if row is not None and row["status"] == "active":
            if on_active == "skip":
                return AddResult("unchanged", self.get(key.asset_id))
            raise DuplicateAssetError(
                f"{key.asset_id} is already on the watchlist ({row['watch_group']} group)")
        if row is not None:
            self._guard_group(row["watch_group"])

        active = self.count_active()
        if active >= self.max_assets:
            raise WatchlistLimitError(
                f"watchlist is full ({active}/{self.max_assets} active assets across stocks and "
                "crypto); remove an asset first"
            )
        in_group = self.count_active(group)
        if in_group >= GROUP_CAPS[group]:
            raise WatchlistLimitError(
                f"the {group} group is full ({in_group}/{GROUP_CAPS[group]}); remove an asset from it first")

        now = _now()
        try:
            if row is None:
                self.conn.execute(
                    "INSERT INTO assets (asset_id, asset_class, venue, symbol, quote_currency, name,"
                    " status, source, approved_at, created_at, updated_at, watch_group, instrument_type,"
                    " underlying) VALUES (?,?,?,?,?,?,'active',?,?,?,?,?,?,?)",
                    (key.asset_id, key.asset_class, key.venue, key.symbol, key.quote_currency,
                     name, source, now, now, now, group, itype, underlying),
                )
                action = "added"
            else:
                self.conn.execute(
                    "UPDATE assets SET status='active', removed_at=NULL, approved_at=?,"
                    " updated_at=?, name=COALESCE(?, name), watch_group=?, instrument_type=?,"
                    " underlying=COALESCE(?, underlying) WHERE asset_id=?",
                    (now, now, name, group, itype, underlying, key.asset_id),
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
            if "watchlist_limit" in msg or "group_limit" in msg:
                raise WatchlistLimitError(msg) from exc
            if "asset_provider_symbols" in msg:
                raise DuplicateAssetError(
                    f"provider symbol already mapped to another asset ({', '.join(mappings)}): {msg}"
                ) from exc
            raise
        self._event(key.asset_id, action, now, f"group={group}")
        return AddResult(action, self.get(key.asset_id))

    def _event(self, asset_id: str, event: str, when: str, detail: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO asset_events (asset_id, event, actor, detail, occurred_at) VALUES (?,?,?,?,?)",
            (asset_id, event, self.actor, detail, when),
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


def _group(group: str) -> str:
    if group not in GROUPS:
        raise ValueError(f"unknown watchlist group {group!r} (expected one of {GROUPS})")
    return group


def _underlying(text: str | None) -> str | None:
    if text is None:
        return None
    cleaned = " ".join(str(text).split())[:300]
    return cleaned or None


def _validate(spec: AssetSpec):
    key = spec.key
    name = validate_name(spec.name)
    if spec.source not in ("user", "fixture"):
        raise ValueError(f"unknown source {spec.source!r}")
    _group(spec.watch_group)
    if spec.instrument_type is not None and spec.instrument_type not in INSTRUMENT_TYPES:
        raise ValueError(f"unknown instrument_type {spec.instrument_type!r}")
    mappings = dict(validate_provider_symbol(p, s) for p, s in spec.provider_symbols.items())
    return key, name, mappings
