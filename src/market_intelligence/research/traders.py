"""Trader research from user-provided, permitted imports.

Manual selection only: no ranking, no win-rate cutoffs, no copying. Every import
records provenance; missing data is flagged, never filled. Derived features are
stored INACTIVE until independent validation exists, and are never fed into
forecasts automatically.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from ..clock import parse_utc, utc_iso
from ..db.connection import write_transaction
from ..errors import InvalidAssetError

COLUMNS = {"trader_id", "asset_id", "side", "opened_at"}
OPTIONAL = {"closed_at", "entry_price", "exit_price", "notes"}
MAX_ROWS = 5000
SELECTION_WARNING = (
    "Selection bias: traders were chosen manually, histories may be incomplete or "
    "survivorship-biased, and past performance does not imply future results. "
    "No orders are copied or implied."
)


def import_trades(conn: sqlite3.Connection, path: Path, source: str, permitted: bool,
                  now: datetime) -> dict:
    if not permitted:
        raise PermissionError("manual trader imports require confirmation that you may store this data")
    path = Path(path)
    rows_read = accepted = rejected = 0
    rejects: list[dict] = []
    seen = set()
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(line for line in fh if not line.lstrip().startswith("#"))
        fields = {(f or "").strip() for f in (reader.fieldnames or [])}
        missing = COLUMNS - fields
        if missing:
            raise ValueError(f"missing required columns: {sorted(missing)}")
        if len(fields - COLUMNS - OPTIONAL):
            raise ValueError(f"unexpected columns: {sorted(fields - COLUMNS - OPTIONAL)}")
        parsed = []
        for raw in reader:
            rows_read += 1
            if rows_read > MAX_ROWS:
                raise ValueError(f"file exceeds {MAX_ROWS} rows")
            try:
                parsed.append(_parse_row(raw))
            except ValueError as exc:
                rejected += 1
                rejects.append({"row": rows_read, "reason": str(exc)})
        with write_transaction(conn):
            imp = conn.execute(
                "INSERT INTO trader_imports (trader_id, source, file_name, imported_at, rows_read,"
                " rows_accepted, rows_rejected, note) VALUES (?,?,?,?,?,?,?,?)",
                (parsed[0]["trader_id"] if parsed else "-", source, path.name, utc_iso(now),
                 rows_read, 0, rejected, SELECTION_WARNING)).lastrowid
            for p in parsed:
                key = (p["trader_id"], p["asset_id"], p["side"], p["opened_at"], p["entry_price"])
                if key in seen:
                    rejected += 1
                    rejects.append({"reason": "duplicate trade in file", "key": list(key)})
                    continue
                seen.add(key)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO trader_trades (import_id, trader_id, asset_id, side, opened_at,"
                    " closed_at, entry_price, exit_price, realized_return, holding_days, flags)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (imp, p["trader_id"], p["asset_id"], p["side"], p["opened_at"], p["closed_at"],
                     p["entry_price"], p["exit_price"], p["realized_return"], p["holding_days"],
                     ",".join(p["flags"])))
                if cur.rowcount:
                    accepted += 1
                else:
                    rejected += 1
                    rejects.append({"reason": "already imported"})
            conn.execute("UPDATE trader_imports SET rows_accepted=?, rows_rejected=? WHERE id=?",
                         (accepted, rejected, imp))
    return {"import_id": imp, "rows_read": rows_read, "accepted": accepted, "rejected": rejected,
            "rejects": rejects[:20], "warning": SELECTION_WARNING}


def _parse_row(raw: dict) -> dict:
    trader_id = (raw.get("trader_id") or "").strip()
    if not trader_id or len(trader_id) > 60 or any(c in trader_id for c in "<>{}"):
        raise ValueError("invalid trader_id")
    asset_id = (raw.get("asset_id") or "").strip().upper()
    if asset_id.count(":") != 3:
        raise InvalidAssetError("asset_id", asset_id, "expected asset_class:VENUE:SYMBOL:QUOTE")
    side = (raw.get("side") or "").strip().lower()
    if side not in ("long", "short"):
        raise ValueError("side must be long or short")
    opened = parse_utc((raw.get("opened_at") or "").strip())
    closed = (raw.get("closed_at") or "").strip()
    closed_at = parse_utc(closed) if closed else None
    if closed_at and closed_at < opened:
        raise ValueError("closed_at before opened_at")
    entry = _num(raw.get("entry_price"))
    exit_ = _num(raw.get("exit_price"))
    flags = []
    if closed_at is None:
        flags.append("open_trade")
    if entry is None or (closed_at and exit_ is None):
        flags.append("missing_prices")
    realized = holding = None
    if entry and exit_ and closed_at:
        g = 1 if side == "long" else -1
        realized = g * (exit_ / entry - 1)
        holding = (closed_at - opened).total_seconds() / 86400
    return {"trader_id": trader_id, "asset_id": asset_id, "side": side,
            "opened_at": utc_iso(opened), "closed_at": utc_iso(closed_at) if closed_at else None,
            "entry_price": entry, "exit_price": exit_, "realized_return": realized,
            "holding_days": holding, "flags": flags}


def _num(v):
    if v in (None, ""):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"price not numeric: {v!r}") from None
    if f <= 0:
        raise ValueError("price must be positive")
    return f


def study(conn: sqlite3.Connection, trader_id: str, now: datetime) -> dict:
    rows = conn.execute("SELECT * FROM trader_trades WHERE trader_id=? ORDER BY opened_at",
                        (trader_id,)).fetchall()
    if not rows:
        raise LookupError(f"no trades imported for {trader_id}")
    closed = [r for r in rows if r["closed_at"] and r["realized_return"] is not None]
    wins = [r for r in closed if r["realized_return"] > 0]
    longs = sum(1 for r in rows if r["side"] == "long")
    holds = sorted(r["holding_days"] for r in rows if r["holding_days"] is not None)
    rets = [r["realized_return"] for r in closed]
    mean = sum(rets) / len(rets) if rets else None
    sd = (sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)) ** 0.5 if len(rets) > 1 else None
    by_asset: dict[str, int] = {}
    for r in rows:
        by_asset[r["asset_id"]] = by_asset.get(r["asset_id"], 0) + 1
    q = (lambda xs, f: xs[min(len(xs) - 1, int(f * len(xs)))] if xs else None)
    sources = [dict(x) for x in conn.execute(
        "SELECT source, file_name, imported_at FROM trader_imports WHERE trader_id=? ORDER BY id DESC LIMIT 5",
        (trader_id,))]
    payload = {
        "trader_id": trader_id, "trades": len(rows), "closed_trades": len(closed),
        "open_trades": len(rows) - len(closed), "long_share": round(longs / len(rows), 3),
        "win_rate_closed": round(len(wins) / len(closed), 3) if closed else None,
        "median_holding_days": q(holds, 0.5),
        "holding_days_p25_p75": [q(holds, 0.25), q(holds, 0.75)] if holds else None,
        "mean_return_closed": round(mean, 5) if mean is not None else None,
        "return_sd_closed": round(sd, 5) if sd is not None else None,
        "worst_closed_return": round(min(rets), 5) if rets else None,
        "asset_preferences": sorted(by_asset.items(), key=lambda kv: -kv[1])[:10],
        "missing_price_trades": sum(1 for r in rows if "missing_prices" in (r["flags"] or "")),
        "first_trade": rows[0]["opened_at"], "last_trade": rows[-1]["opened_at"],
        "assets": sorted(by_asset)[:20], "sources": sources,
        "selection_bias_warning": SELECTION_WARNING,
        "note": "descriptive historical study only; not a recommendation and not a ranking; never copied",
    }
    conn.execute("INSERT INTO trader_studies (trader_id, created_at, payload_json, feature_status, note)"
                 " VALUES (?,?,?,'inactive',?)",
                 (trader_id, utc_iso(now), json.dumps(payload), "features inactive pending independent validation"))
    return payload


def recent_imports(conn, limit: int = 20) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM trader_imports ORDER BY id DESC LIMIT ?", (limit,))]


def recent_studies(conn, limit: int = 20) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM trader_studies ORDER BY id DESC LIMIT ?", (limit,))]


def list_traders(conn) -> list[dict]:
    rows = conn.execute("SELECT trader_id, count(*) n, sum(closed_at IS NOT NULL) closed FROM trader_trades"
                        " GROUP BY trader_id ORDER BY trader_id").fetchall()
    return [{"trader_id": r["trader_id"], "trades": r["n"], "closed": r["closed"]} for r in rows]


def set_feature_status(conn, trader_id: str, validated: bool, note: str) -> None:
    """Only an explicit validation step may activate trader features."""
    conn.execute("UPDATE trader_studies SET feature_status=?, note=? WHERE trader_id=?",
                 ("validated" if validated else "inactive", note, trader_id))
