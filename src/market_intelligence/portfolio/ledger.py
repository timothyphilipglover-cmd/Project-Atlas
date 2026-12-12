"""Hypothetical (paper) portfolio ledger.

Rules:
- Long-only, no leverage, no shorting; positions are capped at `max_position_pct`
  of current equity.
- Fills use the FIRST stored bar strictly AFTER the decision time (`observed_at >
  as_of`), so no decision can fill on information it already had.
- If that bar does not exist, the fill is UNAVAILABLE: the order is refused, never
  priced with a neighbouring or invented value.
- Costs are explicit: half the configured spread plus slippage on each fill, and
  fees in basis points on notional. Every cost is stored per trade.
- This ledger is separate from forecast evaluation; it never reads future data.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from ..calendars import calendar_for
from ..clock import utc_iso
from ..db.connection import write_transaction
from ..errors import FillUnavailable, InsufficientFunds, SimulationError
from ..registry import AssetKey


def _bps(x: float) -> float:
    return x / 10_000.0


def ensure_account(conn: sqlite3.Connection, cfg, version: str, now: datetime) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sim_account WHERE id=1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO sim_account (id, starting_balance, cash, fees_bps, spread_bps, slippage_bps,"
            " benchmark_asset_id, created_at, core_version) VALUES (1,?,?,?,?,?,?,?,?)",
            (cfg.starting_balance, cfg.starting_balance, cfg.fees_bps, cfg.spread_bps, cfg.slippage_bps,
             cfg.benchmark_asset_id or None, utc_iso(now), version))
        row = conn.execute("SELECT * FROM sim_account WHERE id=1").fetchone()
    return row


def _next_bar(conn, asset_id: str, as_of: datetime):
    return conn.execute(
        "SELECT session_date, close, observed_at, data_status, is_synthetic FROM observations"
        " WHERE asset_id=? AND observed_at > ? ORDER BY observed_at LIMIT 1",
        (asset_id, utc_iso(as_of))).fetchone()


def _mark_bar(conn, asset_id: str, as_of: datetime):
    return conn.execute(
        "SELECT session_date, close, observed_at, data_status, is_synthetic FROM observations"
        " WHERE asset_id=? AND observed_at <= ? ORDER BY observed_at DESC LIMIT 1",
        (asset_id, utc_iso(as_of))).fetchone()


def open_position(conn: sqlite3.Connection, asset_id: str, qty: float, as_of: datetime, approve: bool,
                  forecast_id: str | None = None, max_position_pct: float = 20.0) -> dict:
    if approve is not True:
        raise SimulationError("opening a simulated position requires explicit approval")
    if qty <= 0:
        raise SimulationError("qty must be positive")
    acct = conn.execute("SELECT * FROM sim_account WHERE id=1").fetchone()
    if acct is None:
        raise SimulationError("no paper account; initialise it first")
    bar = _next_bar(conn, asset_id, as_of)
    if bar is None:
        raise FillUnavailable("no eligible bar after the decision time; fill unavailable "
                              "(no price is invented)")
    raw = bar["close"]
    unit_cost = _bps(acct["spread_bps"]) / 2 + _bps(acct["slippage_bps"])
    fill = raw * (1 + unit_cost)
    notional = qty * fill
    fees = notional * _bps(acct["fees_bps"])
    cash_after = acct["cash"] - notional - fees
    if cash_after < 0:
        raise InsufficientFunds(f"cost {notional + fees:.2f} exceeds cash {acct['cash']:.2f}")
    equity = summary(conn, as_of)["equity"]
    if (notional + fees) > equity * max_position_pct / 100:
        raise SimulationError(f"position exceeds {max_position_pct:.0f}% of equity (no leverage)")
    with write_transaction(conn):
        pid = conn.execute(
            "INSERT INTO sim_positions (asset_id, qty, entry_session, entry_price, entry_notional,"
            " entry_fees, opened_at, decision_as_of, status, forecast_id) VALUES (?,?,?,?,?,?,?,?, 'open', ?)",
            (asset_id, qty, bar["session_date"], fill, notional, fees, utc_iso(as_of) + " decision",
             utc_iso(as_of), forecast_id)).lastrowid
        conn.execute(
            "INSERT INTO sim_trades (position_id, kind, session, raw_close, fill_price, qty, fees,"
            " spread_cost, slippage_cost, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, "entry", bar["session_date"], raw, fill, qty, fees, qty * raw * _bps(acct["spread_bps"]) / 2,
             qty * raw * _bps(acct["slippage_bps"]), utc_iso(as_of)))
        conn.execute("UPDATE sim_account SET cash=? WHERE id=1", (cash_after,))
    return {"position_id": pid, "session": bar["session_date"], "raw_close": raw, "fill_price": fill,
            "notional": notional, "fees": fees, "cash_after": cash_after,
            "synthetic": bool(bar["is_synthetic"])}


def close_position(conn: sqlite3.Connection, position_id: int, as_of: datetime, approve: bool) -> dict:
    if approve is not True:
        raise SimulationError("closing a simulated position requires explicit approval")
    pos = conn.execute("SELECT * FROM sim_positions WHERE id=?", (position_id,)).fetchone()
    if pos is None:
        raise SimulationError(f"no position {position_id}")
    if pos["status"] != "open":
        raise SimulationError(f"position {position_id} is already closed")
    acct = conn.execute("SELECT * FROM sim_account WHERE id=1").fetchone()
    bar = _next_bar(conn, pos["asset_id"], as_of)
    if bar is None:
        raise FillUnavailable("no eligible bar after the decision time; fill unavailable")
    raw = bar["close"]
    unit_cost = _bps(acct["spread_bps"]) / 2 + _bps(acct["slippage_bps"])
    fill = raw * (1 - unit_cost)
    proceeds = pos["qty"] * fill
    fees = proceeds * _bps(acct["fees_bps"])
    realized = proceeds - fees - pos["entry_notional"] - pos["entry_fees"]
    with write_transaction(conn):
        conn.execute(
            "UPDATE sim_positions SET status='closed', exit_session=?, exit_price=?, exit_fees=?,"
            " realized_pnl=?, closed_at=? WHERE id=?",
            (bar["session_date"], fill, fees, realized, utc_iso(as_of), position_id))
        conn.execute(
            "INSERT INTO sim_trades (position_id, kind, session, raw_close, fill_price, qty, fees,"
            " spread_cost, slippage_cost, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (position_id, "exit", bar["session_date"], raw, fill, pos["qty"], fees,
             pos["qty"] * raw * _bps(acct["spread_bps"]) / 2, pos["qty"] * raw * _bps(acct["slippage_bps"]),
             utc_iso(as_of)))
        conn.execute("UPDATE sim_account SET cash = cash + ? WHERE id=1", (proceeds - fees,))
    return {"position_id": position_id, "session": bar["session_date"], "raw_close": raw, "fill_price": fill,
            "proceeds": proceeds - fees, "realized_pnl": realized}


def _mark(conn, asset_id: str, as_of: datetime, stale_after: int):
    """Latest stored price at or before `as_of`, plus an honest staleness label.

    A mark is stale when the asset's latest bar is more than `stale_after`
    completed sessions behind the mark time. The price shown is always a real
    stored close; the flag and note say how old it is. Only when no bar exists at
    all does the entry price stand in, labelled as such.
    """
    bar = _mark_bar(conn, asset_id, as_of)
    if bar is None:
        return None, True, "no stored bar at or before the mark time: entry price shown"
    behind = 0
    try:
        key = AssetKey.from_id(asset_id)
        cal = calendar_for(key.asset_class, key.venue)
        # Approximate on unverified dates: for a staleness label, over-counting is the safe side.
        behind = cal.sessions_between(date.fromisoformat(str(bar["session_date"])),
                                      cal.last_completed_session(as_of), include_unknown=True)
    except (ValueError, KeyError):  # unknown venue: cannot judge age, do not claim freshness
        behind = 0
    stale = behind > stale_after
    note = f"marked from session {bar['session_date']}, {behind} session(s) behind the mark time" if stale else ""
    return bar, stale, note


def summary(conn: sqlite3.Connection, as_of: datetime, stale_after: int = 1) -> dict:
    acct = conn.execute("SELECT * FROM sim_account WHERE id=1").fetchone()
    if acct is None:
        return {"initialised": False, "equity": 0.0, "cash": 0.0, "positions_value": 0.0,
                "positions": [], "unrealised": 0.0, "realised": 0.0, "exposure_pct": 0.0,
                "total_return": 0.0, "drawdown": None, "benchmark": {"available": False},
                "note": "no paper account initialised"}
    positions, pv, unrealised = [], 0.0, 0.0
    for p in conn.execute("SELECT * FROM sim_positions WHERE status='open' ORDER BY id"):
        bar, stale, note = _mark(conn, p["asset_id"], as_of, stale_after)
        price = p["entry_price"] if bar is None else bar["close"]
        value = p["qty"] * price
        pv += value
        u = value - p["entry_notional"] - p["entry_fees"]
        unrealised += u
        positions.append({
            "position_id": p["id"], "asset_id": p["asset_id"], "qty": p["qty"],
            "entry_session": p["entry_session"], "entry_price": p["entry_price"],
            "mark_session": None if bar is None else bar["session_date"], "mark_price": price,
            "mark_stale": stale, "market_value": round(value, 2), "unrealised_pnl": round(u, 2),
            "note": note,
        })
    equity = acct["cash"] + pv
    realised = conn.execute("SELECT coalesce(sum(realized_pnl),0) FROM sim_positions WHERE status='closed'"
                            ).fetchone()[0]
    hist = [r[0] for r in conn.execute("SELECT equity FROM sim_equity ORDER BY session_date")]
    hist.append(equity)
    peak, max_dd = None, 0.0
    for e in hist:
        peak = e if peak is None or e > peak else peak
        if peak:
            max_dd = max(max_dd, (peak - e) / peak)
    bench = {"available": False}
    if acct["benchmark_asset_id"]:
        first = conn.execute("SELECT close, observed_at FROM observations WHERE asset_id=? AND observed_at <= ?"
                             " ORDER BY observed_at LIMIT 1",
                             (acct["benchmark_asset_id"], utc_iso(as_of))).fetchone()
        last = _mark_bar(conn, acct["benchmark_asset_id"], as_of)
        if first and last and first["close"]:
            bench = {"available": True, "asset_id": acct["benchmark_asset_id"],
                     "return": round(last["close"] / first["close"] - 1, 6),
                     "as_of_session": last["session_date"],
                     "note": "buy-and-hold from the first available bar to the mark time"}
    return {
        "initialised": True, "starting_balance": acct["starting_balance"], "cash": round(acct["cash"], 2),
        "positions_value": round(pv, 2), "equity": round(equity, 2),
        "unrealised": round(unrealised, 2), "realised": round(realised, 2),
        "positions": positions, "exposure_pct": round(100 * pv / equity, 2) if equity else 0.0,
        "total_return": round(equity / acct["starting_balance"] - 1, 6),
        "drawdown": round(max_dd, 6), "benchmark": bench,
        "costs": {"fees_bps": acct["fees_bps"], "spread_bps": acct["spread_bps"],
                  "slippage_bps": acct["slippage_bps"]},
        "note": "hypothetical paper portfolio; no real money, no leverage",
    }


def record_equity(conn: sqlite3.Connection, as_of: datetime, stale_after: int = 1) -> dict:
    s = summary(conn, as_of, stale_after)
    if not s["initialised"]:
        raise SimulationError("no paper account")
    session = conn.execute("SELECT max(session_date) FROM observations WHERE observed_at <= ?",
                           (utc_iso(as_of),)).fetchone()[0]
    if not session:
        raise SimulationError("no observations to date the equity curve")
    bench_close = bench_equity = None
    acct = conn.execute("SELECT benchmark_asset_id FROM sim_account WHERE id=1").fetchone()
    if acct["benchmark_asset_id"]:
        bar = _mark_bar(conn, acct["benchmark_asset_id"], as_of)
        if bar:
            bench_close = bar["close"]
            first = conn.execute("SELECT close FROM observations WHERE asset_id=? AND observed_at <= ?"
                                 " ORDER BY observed_at LIMIT 1",
                                 (acct["benchmark_asset_id"], utc_iso(as_of))).fetchone()
            if first and first["close"]:
                bench_equity = s["starting_balance"] * bar["close"] / first["close"]
    conn.execute(
        "INSERT INTO sim_equity (session_date, cash, positions_value, equity, benchmark_close,"
        " benchmark_equity, created_at) VALUES (?,?,?,?,?,?,?)"
        " ON CONFLICT (session_date) DO UPDATE SET cash=excluded.cash,"
        " positions_value=excluded.positions_value, equity=excluded.equity,"
        " benchmark_close=excluded.benchmark_close, benchmark_equity=excluded.benchmark_equity",
        (session, s["cash"], s["positions_value"], s["equity"], bench_close, bench_equity, utc_iso(as_of)))
    return {"session": session, "equity": s["equity"], "benchmark_equity": bench_equity}


def equity_curve(conn: sqlite3.Connection) -> list[float]:
    return [r["equity"] for r in conn.execute("SELECT equity FROM sim_equity ORDER BY session_date")]


def closed_positions(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM sim_positions WHERE status='closed' ORDER BY id DESC LIMIT ?", (limit,))]


def history(conn: sqlite3.Connection) -> dict:
    return {
        "positions": [dict(r) for r in conn.execute(
            "SELECT * FROM sim_positions ORDER BY id DESC LIMIT 200")],
        "trades": [dict(r) for r in conn.execute(
            "SELECT * FROM sim_trades ORDER BY id DESC LIMIT 400")],
        "equity": [dict(r) for r in conn.execute(
            "SELECT * FROM sim_equity ORDER BY session_date")],
    }


@dataclass(frozen=True)
class FillPolicy:
    spread_bps: float
    slippage_bps: float
    fees_bps: float

    def costs(self, qty: float, raw: float) -> dict:  # pragma: no cover - helper for docs
        return {"spread": qty * raw * _bps(self.spread_bps), "slippage": qty * raw * _bps(self.slippage_bps),
                "fees": qty * raw * _bps(self.fees_bps)}
