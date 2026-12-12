"""Resolve the owner's personal list to exact instruments, and keep it under owner control.

For every supplied entry the resolver records what provider metadata shows, the proposed
instrument, the alternatives, and why. It never silently drops, renames or replaces an
entry:

- resolved:    exactly one live market matches the ticker (the most liquid when several
               dexes list it; the others are kept as alternatives);
- alias:       the entry names the same instrument as another entry, verified by
               provider metadata (e.g. a coin's name -> its ticker);
- unsupported: only delisted markets match;
- unresolved:  nothing matches; similar live tickers are offered as suggestions;
- removed:     the owner explicitly took the entry out (never automatic).

Proposals become final only when the owner confirms them; confirming adds the instrument
to the personal group (approve=True). If the confirmed allocation does not hold exactly
40 distinct instruments, the report says so and asks the owner.
"""

from __future__ import annotations

import difflib
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime

from ..clock import utc_iso
from ..db.connection import write_transaction
from ..providers.hyperliquid import Market
from ..registry import AssetKey, AssetRepository, AssetSpec
from .identities import identity_for
from .owner_list import AMBIGUOUS, OWNER_LIST, PERSONAL_TARGET

DECISION_STATUSES = ("ambiguous", "unresolved", "unsupported")
LISTED_TYPES = ("equity_perp", "etf_perp", "other_perp")


@dataclass
class Resolution:
    entry: str
    position: int
    status: str
    note: str
    asset_id: str | None = None
    alias_of: str | None = None
    provider: str | None = None
    provider_symbol: str | None = None
    instrument_type: str | None = None
    underlying: str | None = None
    evidence: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _market_brief(m: Market) -> dict:
    return {"coin": m.coin, "asset_id": m.asset_id, "dex": m.dex or "main", "delisted": m.delisted,
            "day_notional_volume": m.day_notional_volume, "mark_px": m.mark_px, "fetched_at": m.fetched_at}


def _preferred(markets: list[Market]) -> Market:
    """Main-dex market first; otherwise a HIP-3 listing whose underlying is verified, the
    most liquid first; an unverified listing only when no verified one exists."""
    main = [m for m in markets if m.dex == ""]
    if main:
        return main[0]
    return max(markets, key=lambda m: (identity_for(m.dex, m.symbol).status == "verified",
                                       m.day_notional_volume or 0.0, m.coin))


def resolve_entries(entries, catalogue: list[Market], name_lookup=None) -> list[Resolution]:
    """Pure resolution from provider metadata. `name_lookup(name)` returns a list of
    {"symbol", "name", "id", "source"} records (e.g. CoinGecko search) or raises."""
    by_symbol: dict[str, list[Market]] = {}
    for m in catalogue:
        by_symbol.setdefault(m.symbol, []).append(m)
    live_symbols = sorted({m.symbol for m in catalogue if not m.delisted})
    entries = [str(e).strip().upper() for e in entries]
    out: list[Resolution] = []
    for pos, entry in enumerate(entries, start=1):
        matches = by_symbol.get(entry, [])
        live = [m for m in matches if not m.delisted]
        delisted = [m for m in matches if m.delisted]
        evidence = {"provider": "hyperliquid", "metadata_fetched_at": catalogue[0].fetched_at if catalogue else None,
                    "exact_matches": [_market_brief(m) for m in matches]}
        if live:
            chosen = _preferred(live)
            ident = identity_for(chosen.dex, chosen.symbol)
            alts = [{"kind": "market", **_market_brief(m)} for m in matches if m is not chosen]
            if ident.instrument_type in LISTED_TYPES:
                alts.append({"kind": "listed_stock", "asset_id": None, "provider": "tiingo",
                             "note": f"the listed security {entry} itself (exchange to be confirmed from Tiingo "
                                     "metadata; needs the owner's Tiingo key)"})
            kind = ("main-dex" if chosen.dex == "" else
                    "most liquid verified" if ident.status == "verified" else "most liquid live (unverified)")
            why = f"{chosen.coin} is the {kind} Hyperliquid market for {entry}"
            if len(live) > 1:
                why += f" ({len(live)} live listings; others kept as alternatives)"
            note = why + f". Tracks: {ident.underlying} [{ident.status}]."
            if ident.caveats:
                note += " " + " ".join(ident.caveats)
            out.append(Resolution(entry, pos, "resolved", note[:1000],
                                  chosen.asset_id, None, "hyperliquid", chosen.coin, ident.instrument_type,
                                  ident.underlying, {**evidence, "identity": ident.to_dict()}, alts))
            continue
        suggestions = [{"kind": "suggestion", **_market_brief(by_symbol[s][0])}
                       for s in difflib.get_close_matches(entry, live_symbols, n=4, cutoff=0.6)]
        alias = _alias(entry, entries, by_symbol, name_lookup, evidence)
        if alias is not None:
            out.append(alias(pos))
            continue
        if delisted:
            out.append(Resolution(entry, pos, "unsupported",
                                  f"only delisted market(s) match {entry}: {', '.join(m.coin for m in delisted)}; "
                                  "no live data. Owner decision needed (keep as unavailable, choose a "
                                  "suggested market, or remove).", None, None, "hyperliquid", None, None, None,
                                  evidence, suggestions))
            continue
        out.append(Resolution(entry, pos, "unresolved",
                              f"no Hyperliquid market or verified name matches {entry}. Owner decision needed"
                              + (f"; similar live tickers: {', '.join(s['coin'] for s in suggestions)}"
                                 if suggestions else "") + ".",
                              None, None, None, None, None, None, evidence, suggestions))
    return out


def _alias(entry, entries, by_symbol, name_lookup, evidence):
    """Name -> ticker via provider metadata. Only an exact (case-insensitive) name match
    to a coin whose ticker has a live main-dex market counts as verified."""
    if name_lookup is None:
        evidence["name_lookup"] = "not performed (no metadata source configured)"
        return None
    try:
        found = name_lookup(entry)
    except Exception as exc:  # metadata source down: leave unresolved, say why
        evidence["name_lookup"] = f"failed: {type(exc).__name__}: {exc}"[:200]
        return None
    exact = [f for f in found if str(f.get("name", "")).strip().upper() == entry]
    evidence["name_lookup"] = {"source": (found[0].get("source") if found else None), "query": entry,
                               "exact_name_matches": exact[:3]}
    if len(exact) != 1:
        return None
    ticker = str(exact[0].get("symbol", "")).upper()
    live_main = [m for m in by_symbol.get(ticker, []) if m.dex == "" and not m.delisted]
    if not live_main or ticker == entry:
        return None
    m = live_main[0]
    ident = identity_for(m.dex, m.symbol)
    target = ticker if ticker in entries else None
    if target:
        return lambda pos: Resolution(
            entry, pos, "alias", f"'{entry}' is the name of the coin with ticker {ticker} "
            f"({exact[0].get('source')}: id {exact[0].get('id')}); same instrument as entry {ticker}. "
            "Counted once.", m.asset_id, target, "hyperliquid", m.coin, ident.instrument_type, ident.underlying,
            evidence, [])
    return lambda pos: Resolution(
        entry, pos, "resolved", f"'{entry}' is the name of the coin with ticker {ticker} "
        f"({exact[0].get('source')}); {m.coin} is its main-dex market.", m.asset_id, None, "hyperliquid",
        m.coin, ident.instrument_type, ident.underlying, evidence, [])


# -- persistence -----------------------------------------------------------------

def store(conn: sqlite3.Connection, resolutions: list[Resolution], now: datetime, actor: str = "atlas-resolver",
          keep_confirmed: bool = True) -> dict:
    """Write proposals. Entries the owner already confirmed or removed are left as they are."""
    written = kept = 0
    with write_transaction(conn):
        for r in resolutions:
            row = conn.execute("SELECT confirmed_at FROM personal_allocation WHERE entry=?", (r.entry,)).fetchone()
            if row is not None and row["confirmed_at"] and keep_confirmed:
                kept += 1
                continue
            conn.execute(
                "INSERT INTO personal_allocation (entry, position, status, asset_id, alias_of, provider,"
                " provider_symbol, instrument_type, underlying, note, evidence_json, candidates_json, resolved_at,"
                " confirmed_at, confirmed_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)"
                " ON CONFLICT (entry) DO UPDATE SET position=excluded.position, status=excluded.status,"
                " asset_id=excluded.asset_id, alias_of=excluded.alias_of, provider=excluded.provider,"
                " provider_symbol=excluded.provider_symbol, instrument_type=excluded.instrument_type,"
                " underlying=excluded.underlying, note=excluded.note, evidence_json=excluded.evidence_json,"
                " candidates_json=excluded.candidates_json, resolved_at=excluded.resolved_at,"
                " confirmed_at=NULL, confirmed_by=NULL",
                (r.entry, r.position, r.status, r.asset_id, r.alias_of, r.provider, r.provider_symbol,
                 r.instrument_type, r.underlying, r.note, json.dumps(r.evidence, default=str),
                 json.dumps(r.candidates, default=str), utc_iso(now)))
            _event(conn, r.entry, "resolved", f"{r.status}: {r.asset_id or '-'}", actor, now)
            written += 1
    return {"written": written, "kept_confirmed": kept}


def _event(conn, entry, event, detail, actor, now):
    conn.execute("INSERT INTO allocation_events (entry, event, detail, actor, occurred_at) VALUES (?,?,?,?,?)",
                 (entry, event, detail[:500] if detail else None, actor, utc_iso(now)))


def rows(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM personal_allocation ORDER BY position"):
        d = dict(r)
        d["evidence"] = json.loads(d.pop("evidence_json") or "{}")
        d["candidates"] = json.loads(d.pop("candidates_json") or "[]")
        out.append(d)
    return out


def report(conn: sqlite3.Connection) -> dict:
    """Counts and the questions the owner must answer before the allocation is final."""
    items = rows(conn)
    instruments = sorted({r["asset_id"] for r in items if r["status"] in ("resolved", "alias") and r["asset_id"]})
    pending = [r for r in items if r["status"] in DECISION_STATUSES]
    unconfirmed = [r for r in items if r["status"] in ("resolved", "alias") and not r["confirmed_at"]]
    active = {a for (a,) in conn.execute(
        "SELECT asset_id FROM assets WHERE status='active' AND watch_group='personal'")}
    distinct = len(instruments)
    questions = []
    listed = [r for r in items if r["status"] != "removed"]
    if items and len(listed) != PERSONAL_TARGET:
        questions.append(f"The list has {len(listed)} entries, not {PERSONAL_TARGET}"
                         + (" (as supplied)." if len(listed) == len(items) else " after your removals."))
    for r in items:
        if r["status"] == "alias" and not r["confirmed_at"]:
            questions.append(f"{r['entry']} resolves to the same instrument as {r['alias_of']} "
                             f"({r['asset_id']}); it is counted once. Confirm, or name a different instrument.")
        elif r["entry"] in AMBIGUOUS and r["status"] == "resolved" and not r["note"].startswith("owner chose"):
            questions.append(f"{r['entry']}: {AMBIGUOUS[r['entry']]}")
    for r in pending:
        sugg = ", ".join(c.get("coin") or c.get("asset_id") or "" for c in r["candidates"] if c.get("coin"))
        text = f"{r['entry']}: {r['status']} — {r['note']}"
        if sugg and "similar live tickers" not in r["note"]:
            text += f" Suggestions: {sugg}."
        questions.append(text)
    if items and distinct + len(pending) != PERSONAL_TARGET:
        questions.append(f"Resolved entries give {distinct} distinct instruments and {len(pending)} need a decision; "
                         f"the personal group is meant to hold exactly {PERSONAL_TARGET}.")
    return {
        "entries": len(items), "distinct_instruments": distinct, "needs_decision": len(pending),
        "awaiting_confirmation": len(unconfirmed), "on_watchlist": len(active & set(instruments)),
        "target": PERSONAL_TARGET,
        "final": bool(items) and not pending and not unconfirmed and distinct == PERSONAL_TARGET,
        "questions": questions, "rows": items,
    }


def choose(conn: sqlite3.Connection, entry: str, catalogue: list[Market], coin: str, now: datetime,
           actor: str = "owner") -> dict:
    """The owner picks the instrument for an entry (e.g. MSRT -> xyz:MSTR). Confirmed at once."""
    entry = entry.strip().upper()
    market = next((m for m in catalogue if m.coin == coin), None)
    if market is None or market.delisted:
        raise ValueError(f"{coin!r} is not a live Hyperliquid market")
    ident = identity_for(market.dex, market.symbol)
    with write_transaction(conn):
        row = conn.execute("SELECT entry FROM personal_allocation WHERE entry=?", (entry,)).fetchone()
        if row is None:
            raise LookupError(f"{entry} is not in the personal allocation")
        conn.execute("UPDATE personal_allocation SET status='resolved', asset_id=?, alias_of=NULL,"
                     " provider='hyperliquid', provider_symbol=?, instrument_type=?, underlying=?, note=?,"
                     " confirmed_at=?, confirmed_by=? WHERE entry=?",
                     (market.asset_id, market.coin, ident.instrument_type, ident.underlying,
                      f"owner chose {market.coin} for {entry}. Tracks: {ident.underlying} [{ident.status}].",
                      utc_iso(now), actor, entry))
        _event(conn, entry, "changed", f"owner chose {market.coin}", actor, now)
    return {"entry": entry, "asset_id": market.asset_id}


def remove_entry(conn: sqlite3.Connection, entry: str, now: datetime, actor: str = "owner") -> None:
    """Explicit owner removal; the row stays (status 'removed') so the change is visible."""
    entry = entry.strip().upper()
    with write_transaction(conn):
        cur = conn.execute("UPDATE personal_allocation SET status='removed', alias_of=NULL, confirmed_at=?,"
                           " confirmed_by=?, note=? WHERE entry=?",
                           (utc_iso(now), actor, f"removed by {actor}", entry))
        if cur.rowcount == 0:
            raise LookupError(f"{entry} is not in the personal allocation")
        _event(conn, entry, "removed", None, actor, now)


def add_entry(conn: sqlite3.Connection, entry: str, now: datetime, actor: str = "owner") -> None:
    """Owner adds a new entry to the list; resolve it afterwards."""
    entry = entry.strip().upper()
    pos = (conn.execute("SELECT max(position) FROM personal_allocation").fetchone()[0] or 0) + 1
    with write_transaction(conn):
        conn.execute("INSERT INTO personal_allocation (entry, position, status, note, evidence_json, candidates_json,"
                     " resolved_at) VALUES (?,?,'unresolved','added by owner; not resolved yet','{}','[]',?)",
                     (entry, pos, utc_iso(now)))
        _event(conn, entry, "added", None, actor, now)


def confirm(conn: sqlite3.Connection, entries: list[str] | None, now: datetime, *, approve: bool,
            actor: str = "owner", max_assets: int = 50) -> dict:
    """Owner confirms resolved proposals and puts the instruments on the personal watchlist.

    `entries=None` confirms every resolved/alias proposal. Entries that need a decision are
    never confirmed implicitly.
    """
    if approve is not True:
        from ..errors import ApprovalRequired
        raise ApprovalRequired("confirming the personal allocation requires --approve")
    wanted = None if entries is None else {e.strip().upper() for e in entries}
    items = [r for r in rows(conn) if (wanted is None or r["entry"] in wanted)]
    blocked = [r["entry"] for r in items if r["status"] in DECISION_STATUSES]
    todo = [r for r in items if r["status"] in ("resolved", "alias")]
    repo = AssetRepository(conn, max_assets=max_assets, actor=actor)
    added, unchanged = [], []
    for r in todo:
        if r["status"] == "resolved" and r["asset_id"]:
            key = AssetKey.from_id(r["asset_id"])
            res = repo.add_many([AssetSpec(key.asset_class, key.venue, key.symbol, key.quote_currency,
                                           name=r["entry"], provider_symbols={"hyperliquid": r["provider_symbol"]}
                                           if r["provider"] == "hyperliquid" else {},
                                           watch_group="personal", instrument_type=r["instrument_type"],
                                           underlying=r["underlying"])], approve=True)[0]
            (added if res.action != "unchanged" else unchanged).append(r["asset_id"])
    with write_transaction(conn):
        for r in todo:
            if not r["confirmed_at"]:
                conn.execute("UPDATE personal_allocation SET confirmed_at=?, confirmed_by=? WHERE entry=?",
                             (utc_iso(now), actor, r["entry"]))
                _event(conn, r["entry"], "confirmed", r["asset_id"], actor, now)
    return {"confirmed": [r["entry"] for r in todo], "added": added, "already_on_watchlist": unchanged,
            "needs_decision": blocked}


def owner_entries(conn: sqlite3.Connection) -> list[str]:
    stored = [r["entry"] for r in conn.execute(
        "SELECT entry FROM personal_allocation WHERE status <> 'removed' ORDER BY position")]
    return stored or list(OWNER_LIST)


def rows_for_asset(conn: sqlite3.Connection, asset_id: str) -> list[dict]:
    """The owner-list entries that point at this instrument (e.g. SOL and SOLANA)."""
    return [r for r in rows(conn) if r["asset_id"] == asset_id and r["status"] in ("resolved", "alias")]
