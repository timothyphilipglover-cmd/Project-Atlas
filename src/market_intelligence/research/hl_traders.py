"""Selected-trader research from Hyperliquid public on-chain fills (read-only).

The owner chooses a trader (for example one seen on Legend, which executes on
Hyperliquid) and supplies that trader's public 0x address. Atlas reads the address's
fills from Hyperliquid's public Info API (`userFillsByTime`; no account, no key),
rebuilds round-trip trades per market and stores them in the same trader tables as
manual imports, with provenance. Nothing is ranked, copied or replicated, and derived
features stay INACTIVE until independently validated (research/traders.py).

Limits (Hyperliquid docs, 2026-12-12): at most 2000 fills per response and only the
10 000 most recent fills are available, so long histories are truncated; a position
already open when the window starts is flagged `opened_before_window` and has no
entry price.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ..clock import utc_iso
from ..db.connection import write_transaction
from ..providers.hyperliquid import QUOTE, venue_for_dex
from .traders import SELECTION_WARNING

SOURCE = "hyperliquid /info userFillsByTime (public on-chain fills)"
MAX_FILLS = 10_000
EPS = 1e-12


def asset_id_for_coin(coin: str) -> str:
    dex, _, sym = coin.rpartition(":")
    return f"crypto:{venue_for_dex(dex)}:{sym.upper()}:{QUOTE}"


@dataclass
class _Open:
    side: str
    opened_at: datetime
    qty_in: float = 0.0
    cost_in: float = 0.0
    qty_out: float = 0.0
    value_out: float = 0.0
    flags: list = field(default_factory=list)


def fetch_fills(provider, address: str, start: datetime, end: datetime) -> list[dict]:
    """All fills in [start, end], paginated forward by time, capped at MAX_FILLS."""
    out: list[dict] = []
    cursor = start
    while cursor <= end and len(out) < MAX_FILLS:
        page = provider.user_fills(address, cursor, end)
        page = [f for f in page if isinstance(f, dict) and isinstance(f.get("time"), (int, float))]
        if not page:
            break
        out.extend(page)
        last = max(f["time"] for f in page)
        nxt = datetime.fromtimestamp(last / 1000 + 0.001, timezone.utc)
        if nxt <= cursor or len(page) < 2000:
            break
        cursor = nxt
    seen, uniq = set(), []
    for f in sorted(out, key=lambda f: (f["time"], str(f.get("tid", "")))):
        k = (f.get("tid"), f.get("hash"), f["time"], f.get("coin"), f.get("px"), f.get("sz"))
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq[:MAX_FILLS]


def trades_from_fills(fills: list[dict]) -> list[dict]:
    """Rebuild round trips per coin from signed position changes."""
    by_coin: dict[str, list[dict]] = {}
    for f in fills:
        try:
            float(f["px"]), float(f["sz"]), float(f.get("startPosition", 0))
        except (KeyError, TypeError, ValueError):
            continue
        if f.get("side") not in ("B", "A") or not f.get("coin"):
            continue
        by_coin.setdefault(str(f["coin"]), []).append(f)
    trades = []
    for coin, rows in by_coin.items():
        rows.sort(key=lambda f: f["time"])
        aid = asset_id_for_coin(coin)
        pos = float(rows[0].get("startPosition", 0))
        cur: _Open | None = None
        if abs(pos) > EPS:
            t0 = datetime.fromtimestamp(rows[0]["time"] / 1000, timezone.utc)
            cur = _Open("long" if pos > 0 else "short", t0, flags=["opened_before_window", "missing_prices"])
        for f in rows:
            px, sz = float(f["px"]), float(f["sz"])
            t = datetime.fromtimestamp(f["time"] / 1000, timezone.utc)
            delta = sz if f["side"] == "B" else -sz
            new = pos + delta
            if cur is None and abs(new) > EPS:
                cur = _Open("long" if new > 0 else "short", t, qty_in=abs(new), cost_in=abs(new) * px)
            elif cur is not None:
                if abs(new) > abs(pos) + EPS and (new > 0) == (pos > 0):
                    cur.qty_in += abs(delta)
                    cur.cost_in += abs(delta) * px
                else:
                    closing = min(abs(delta), abs(pos))
                    cur.qty_out += closing
                    cur.value_out += closing * px
                    if abs(new) <= EPS or (new > 0) != (pos > 0):
                        trades.append(_finish(aid, cur, t))
                        cur = None
                        if abs(new) > EPS:  # flipped through zero: the remainder opens a new trade
                            cur = _Open("long" if new > 0 else "short", t, qty_in=abs(new),
                                        cost_in=abs(new) * px)
            pos = new
        if cur is not None:
            trades.append(_finish(aid, cur, None))
    return sorted(trades, key=lambda r: (r["opened_at"], r["asset_id"]))


def _finish(asset_id: str, o: _Open, closed_at: datetime | None) -> dict:
    entry = o.cost_in / o.qty_in if o.qty_in > EPS and "opened_before_window" not in o.flags else None
    exit_ = o.value_out / o.qty_out if closed_at and o.qty_out > EPS else None
    flags = list(o.flags)
    if closed_at is None:
        flags.append("open_trade")
    realized = holding = None
    if entry and exit_ and closed_at:
        g = 1 if o.side == "long" else -1
        realized = g * (exit_ / entry - 1)
    if closed_at:
        holding = (closed_at - o.opened_at).total_seconds() / 86400
    return {"asset_id": asset_id, "side": o.side, "opened_at": utc_iso(o.opened_at),
            "closed_at": utc_iso(closed_at) if closed_at else None, "entry_price": entry,
            "exit_price": exit_, "realized_return": realized, "holding_days": holding,
            "flags": sorted(set(flags))}


def import_address(conn: sqlite3.Connection, provider, address: str, trader_id: str, now: datetime,
                   days: int = 180) -> dict:
    """Fetch an owner-selected address's public fills and store the rebuilt trades."""
    end = now
    start = now - timedelta(days=days)
    fills = fetch_fills(provider, address, start, end)
    trades = trades_from_fills(fills)
    accepted = updated = 0
    with write_transaction(conn):
        imp = conn.execute(
            "INSERT INTO trader_imports (trader_id, source, file_name, imported_at, rows_read, rows_accepted,"
            " rows_rejected, note) VALUES (?,?,?,?,?,?,?,?)",
            (trader_id, SOURCE, address.lower(), utc_iso(now), len(fills), 0, 0,
             f"{len(fills)} fills {utc_iso(start)}..{utc_iso(end)}"
             + (" (capped at the 10000 most recent fills)" if len(fills) >= MAX_FILLS else "")
             + ". " + SELECTION_WARNING)).lastrowid
        for t in trades:
            # `entry_price IS ?` also matches NULL (positions opened before the window).
            row = conn.execute("SELECT id, closed_at FROM trader_trades WHERE trader_id=? AND asset_id=? AND side=?"
                               " AND opened_at=? AND entry_price IS ?",
                               (trader_id, t["asset_id"], t["side"], t["opened_at"], t["entry_price"])).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO trader_trades (import_id, trader_id, asset_id, side, opened_at, closed_at,"
                    " entry_price, exit_price, realized_return, holding_days, flags) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (imp, trader_id, t["asset_id"], t["side"], t["opened_at"], t["closed_at"], t["entry_price"],
                     t["exit_price"], t["realized_return"], t["holding_days"], ",".join(t["flags"])))
                accepted += 1
            elif row["closed_at"] is None and t["closed_at"]:
                conn.execute("UPDATE trader_trades SET closed_at=?, exit_price=?, realized_return=?, holding_days=?,"
                             " flags=? WHERE id=?", (t["closed_at"], t["exit_price"], t["realized_return"],
                                                     t["holding_days"], ",".join(t["flags"]), row["id"]))
                updated += 1
        conn.execute("UPDATE trader_imports SET rows_accepted=? WHERE id=?", (accepted, imp))
    return {"import_id": imp, "fills": len(fills), "trades": len(trades), "new": accepted, "closed_since": updated,
            "truncated": len(fills) >= MAX_FILLS, "source": SOURCE, "warning": SELECTION_WARNING}
