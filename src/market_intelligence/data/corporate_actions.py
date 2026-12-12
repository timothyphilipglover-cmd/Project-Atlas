"""Corporate actions: explicit, user-supplied records. Nothing is inferred.

A record states what happened to a stock on its ex-date. Prices before the ex-date are
multiplied by `price_factor` to be comparable with prices from the ex-date on (a 2-for-1
split has ratio 2 and price factor 0.5). Records come only from files the user may store,
each with a declared coverage window: the user's statement that the file lists every action
for the asset in that period (a header-only file states "no actions").

Policy (docs/datasets.md):
* split, stock_dividend: price factor = 1 / ratio, applied in derived series and outcomes.
* spin_off, other: the factor if the source gives one; otherwise the effect is unknown, so
  a derived series restarts at the ex-date and outcomes spanning it are void.
* cash_dividend: not applied. Series and outcomes measure price return, not total return.
* symbol_change: no price effect.

Stored observations are never modified. Adjusted bars are derived on read, versioned by a
digest of their inputs, and only from actions whose ex-date is on or before the last bar
used (no look-ahead). Records are append-only: a corrected record supersedes the earlier
one for the same type and ex-date, and both stay stored.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from ..clock import Clock, utc_iso
from ..db.connection import write_transaction
from ..registry import AssetKey
from .manual_import import ImportRefused, _read, restricted_reason
from .store import StoredBar, load_series, series_basis

TYPES = ("split", "stock_dividend", "cash_dividend", "spin_off", "symbol_change", "other")
PRICE_TYPES = frozenset({"split", "stock_dividend", "spin_off", "other"})
SHARE_TYPES = frozenset({"split", "stock_dividend"})  # also rescale volume
COLUMNS = ("ex_date", "type", "ratio", "amount", "currency", "price_factor", "description")
METHOD = "adj-1"
MAX_ROWS = 2000


@dataclass(frozen=True)
class Action:
    id: int
    asset_id: str
    action_type: str
    ex_date: date
    ratio: float | None
    amount: float | None
    currency: str | None
    price_factor: float | None
    description: str
    source: str
    raw_hash: str
    supersedes: int | None = None

    @property
    def affects_price(self) -> bool:
        return self.action_type in PRICE_TYPES

    @property
    def factor_known(self) -> bool:
        return self.price_factor is not None

    def label(self) -> str:
        what = f"{self.action_type} ratio {self.ratio:g}" if self.ratio else self.action_type
        return f"{what} ex {self.ex_date} (record #{self.id})"


def _action(r) -> Action:
    return Action(r["id"], r["asset_id"], r["action_type"], date.fromisoformat(r["ex_date"]), r["ratio"],
                  r["amount"], r["currency"], r["price_factor"], r["description"], r["source"],
                  r["raw_hash"], r["supersedes"])


def effective_actions(conn: sqlite3.Connection, asset_id: str) -> list[Action]:
    """The newest record per (type, ex-date), oldest ex-date first. Superseded records stay
    stored for audit (`all_actions`)."""
    rows = conn.execute(
        "SELECT * FROM corporate_actions c WHERE asset_id=? AND id = (SELECT max(id) FROM corporate_actions"
        " WHERE asset_id=c.asset_id AND action_type=c.action_type AND ex_date=c.ex_date)"
        " ORDER BY ex_date, id", (asset_id,)).fetchall()
    return [_action(r) for r in rows]


def all_actions(conn: sqlite3.Connection, asset_id: str) -> list[Action]:
    return [_action(r) for r in conn.execute(
        "SELECT * FROM corporate_actions WHERE asset_id=? ORDER BY ex_date, id", (asset_id,))]


def coverage(conn: sqlite3.Connection, asset_id: str) -> list[tuple[date, date]]:
    """Declared coverage windows, merged where they touch or overlap."""
    merged: list[list[date]] = []
    for a, b in conn.execute("SELECT covers_from, covers_to FROM action_imports WHERE asset_id=?"
                             " ORDER BY covers_from, covers_to", (asset_id,)):
        a, b = date.fromisoformat(a), date.fromisoformat(b)
        if merged and a <= merged[-1][1] + timedelta(days=1):
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def covers(conn: sqlite3.Connection, asset_id: str, first: date, last: date) -> bool:
    """True if one declared window spans the whole period [first, last]."""
    return any(a <= first and last <= b for a, b in coverage(conn, asset_id))


def _number(row: dict, name: str, where: str) -> float | None:
    text = row.get(name, "")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise ImportRefused(f"{where}: {name} {text!r} is not a number") from None
    if not value > 0 or value != value or value == float("inf"):
        raise ImportRefused(f"{where}: {name} must be a positive number")
    return value


def _parse_actions(text: str, covers_from: date, covers_to: date) -> list[dict]:
    lines = [ln for ln in io.StringIO(text.removeprefix("﻿"), newline="") if not ln.lstrip().startswith("#")]
    reader = csv.DictReader(lines)
    names = {(f or "").strip().lower() for f in reader.fieldnames or []}
    if not {"ex_date", "type"} <= names:
        raise ImportRefused(f"actions CSV must have the header {','.join(COLUMNS)}")
    out, seen = [], set()
    for n, raw in enumerate(reader, start=2):
        if n > MAX_ROWS + 1:
            raise ImportRefused(f"file exceeds {MAX_ROWS} rows")
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        where = f"row {n}"
        try:
            ex = date.fromisoformat(row.get("ex_date", ""))
        except ValueError:
            raise ImportRefused(f"{where}: ex_date must be YYYY-MM-DD") from None
        if not covers_from <= ex <= covers_to:
            raise ImportRefused(f"{where}: ex_date {ex} is outside the declared coverage "
                                f"{covers_from}..{covers_to}")
        kind = row.get("type", "").lower()
        if kind not in TYPES:
            raise ImportRefused(f"{where}: type must be one of {', '.join(TYPES)}")
        if (kind, ex) in seen:
            raise ImportRefused(f"{where}: {kind} on {ex} is listed twice")
        seen.add((kind, ex))
        ratio, amount, factor = (_number(row, f, where) for f in ("ratio", "amount", "price_factor"))
        currency = row.get("currency", "").upper() or None
        if kind in SHARE_TYPES:
            if ratio is None:
                raise ImportRefused(f"{where}: {kind} needs a ratio (shares after per share before, "
                                    "e.g. 2 for a 2-for-1 split, 0.1 for a 1-for-10 reverse split)")
            implied = 1 / ratio
            if factor is not None and abs(factor - implied) > 1e-9 * implied:
                raise ImportRefused(f"{where}: price_factor {factor:g} contradicts ratio {ratio:g}")
            factor = implied
        elif kind == "cash_dividend":
            if amount is None or not currency:
                raise ImportRefused(f"{where}: cash_dividend needs amount and currency")
            if factor is not None:
                raise ImportRefused(f"{where}: cash dividends are not applied to prices (price-return "
                                    "policy); leave price_factor empty")
        elif kind == "symbol_change" and factor is not None:
            raise ImportRefused(f"{where}: a symbol change has no price effect; leave price_factor empty")
        rec = {"action_type": kind, "ex_date": ex.isoformat(), "ratio": ratio, "amount": amount,
               "currency": currency, "price_factor": factor, "description": row.get("description", "")[:500]}
        rec["raw_hash"] = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
        out.append(rec)
    return out


def import_actions(
    conn: sqlite3.Connection,
    path: Path,
    key: AssetKey,
    source: str,
    permitted: bool,
    covers_from: date,
    covers_to: date,
    clock: Clock,
) -> dict:
    """Import a user-supplied corporate-actions CSV (header: ex_date,type,ratio,amount,
    currency,price_factor,description) for one stock. All-or-nothing: any invalid row
    refuses the whole file and nothing is stored."""
    source = source.strip()
    if not permitted:
        raise ImportRefused("corporate-action imports need explicit permission (--permitted): confirm "
                            "you are allowed to store these records", code=3)
    if not source:
        raise ImportRefused("--source must say where the records came from")
    why = restricted_reason(source)
    if why:
        raise ImportRefused(f"source {source!r} is not accepted: {why}")
    if key.asset_class != "stock":
        raise ImportRefused("corporate actions apply to stocks only; crypto forks, airdrops and "
                            "redenominations are not modelled (docs/datasets.md)")
    if covers_from > covers_to:
        raise ImportRefused("--covers-from must not be after --covers-to")
    if conn.execute("SELECT 1 FROM assets WHERE asset_id=?", (key.asset_id,)).fetchone() is None:
        raise ImportRefused(f"{key.asset_id} is not on the watchlist")
    text, prov = _read(Path(path))
    rows = _parse_actions(text, covers_from, covers_to)
    now = utc_iso(clock.now())
    with write_transaction(conn):
        current = {(a.action_type, a.ex_date.isoformat()): a for a in effective_actions(conn, key.asset_id)}
        plan, duplicate = [], 0
        for r in rows:
            cur = current.get((r["action_type"], r["ex_date"]))
            if cur and cur.raw_hash == r["raw_hash"]:
                duplicate += 1
            else:
                plan.append((r, cur.id if cur else None))
        corrected = sum(1 for _, sup in plan if sup)
        import_id = conn.execute(
            "INSERT INTO action_imports (asset_id, source, file, sha256, bytes, covers_from, covers_to, rows,"
            " inserted, duplicate, corrected, permitted_by_user, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (key.asset_id, source, prov["file"], prov["sha256"], prov["bytes"], covers_from.isoformat(),
             covers_to.isoformat(), len(rows), len(plan) - corrected, duplicate, corrected, now)).lastrowid
        for r, sup in plan:
            conn.execute(
                "INSERT INTO corporate_actions (asset_id, action_type, ex_date, ratio, amount, currency,"
                " price_factor, description, source, import_id, supersedes, raw_hash, recorded_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key.asset_id, r["action_type"], r["ex_date"], r["ratio"], r["amount"], r["currency"],
                 r["price_factor"], r["description"], source, import_id, sup, r["raw_hash"], now))
    return {"import_id": import_id, "asset_id": key.asset_id, "rows": len(rows),
            "inserted": len(plan) - corrected, "duplicate": duplicate, "corrected": corrected,
            "covers": [covers_from.isoformat(), covers_to.isoformat()], "sha256": prov["sha256"]}


def _back_adjust(seg: list[StoredBar], known: list[Action]) -> list[StoredBar]:
    ex_dates = {a.ex_date for a in known}
    out = []
    for b in seg:
        f = vf = 1.0
        for a in known:
            if b.session_date < a.ex_date:
                f *= a.price_factor
                if a.action_type in SHARE_TYPES:
                    vf *= a.price_factor
        flags = b.quality_flags
        if b.session_date in ex_dates and "outlier_return" in flags.split(","):
            # The jump is explained by a recorded action; it is not a price anomaly here.
            flags = ",".join("corporate_action" if x == "outlier_return" else x for x in flags.split(","))
        if f == 1.0 and flags == b.quality_flags:
            out.append(b)
            continue
        out.append(replace(b, open=b.open * f, high=b.high * f, low=b.low * f, close=b.close * f,
                           volume=b.volume / vf, quality_flags=flags))
    return out


def segments(bars: list[StoredBar], acts: list[Action]) -> tuple[list[list[StoredBar]], dict]:
    """Split a raw, unadjusted series at price-affecting actions whose factor is unknown, and
    back-adjust each segment with the known factors inside it. Only actions with an ex-date
    on or before the last bar are used."""
    if not bars:
        return [], {"applied": [], "restarted_at": None, "cuts": []}
    first, last = bars[0].session_date, bars[-1].session_date
    relevant = [a for a in acts if a.affects_price and first < a.ex_date <= last]
    cuts = sorted({a.ex_date for a in relevant if not a.factor_known})
    segs: list[list[StoredBar]] = [[]]
    pending = list(cuts)
    for b in bars:
        while pending and b.session_date >= pending[0]:
            pending.pop(0)
            if segs[-1]:
                segs.append([])
        segs[-1].append(b)
    out, applied = [], []
    for seg in (s for s in segs if s):
        known = [a for a in relevant if a.factor_known and seg[0].session_date < a.ex_date <= seg[-1].session_date]
        applied += [a.id for a in known]
        out.append(_back_adjust(seg, known))
    return out, {"applied": applied, "restarted_at": cuts[-1].isoformat() if cuts else None,
                 "cuts": [c.isoformat() for c in cuts]}


def _version(basis, bars: list[StoredBar], acts: list[Action]) -> str:
    payload = [METHOD, basis, [(b.session_date.isoformat(), b.open, b.high, b.low, b.close, b.volume) for b in bars],
               sorted(a.raw_hash for a in acts)]
    return f"{METHOD}:" + hashlib.sha256(json.dumps(payload).encode()).hexdigest()[:16]


def adjusted_segments(conn: sqlite3.Connection, key: AssetKey, provider: str,
                      available_at: datetime | None = None) -> tuple[list[list[StoredBar]], dict]:
    """Every derived segment of one series as of `available_at` (for evaluation, where each
    segment is treated as its own series). See `adjusted_series` for the info dict."""
    bars = load_series(conn, key.asset_id, provider, available_at)
    basis = series_basis(conn, key.asset_id, provider)
    info = {"basis": basis, "method": METHOD, "applied": [], "restarted_at": None, "cuts": []}
    acts: list[Action] = []
    if key.asset_class == "stock" and basis == "none" and bars:
        acts = [a for a in effective_actions(conn, key.asset_id) if a.ex_date <= bars[-1].session_date]
        segs, more = segments(bars, acts)
        info.update(more)
    else:
        # Provider-adjusted series are used as delivered; crypto has no corporate actions.
        segs = [bars] if bars else []
    info["version"] = _version(basis, bars, acts)
    return segs, info


def adjusted_series(conn: sqlite3.Connection, key: AssetKey, provider: str,
                    available_at: datetime | None = None) -> tuple[list[StoredBar], dict]:
    """The bars a forecast may use: the most recent derived segment, split-adjusted with the
    recorded factors. `info` has the basis, the applied action ids, `restarted_at` (ex-date
    of the last action with an unknown factor, or None) and a `version` digest of the inputs."""
    segs, info = adjusted_segments(conn, key, provider, available_at)
    return (segs[-1] if segs else []), info
