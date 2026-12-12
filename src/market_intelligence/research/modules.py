"""Independent research modules. Each returns one Evidence record; none can
block the others, and unavailable sources say so instead of guessing."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from statistics import median

from ..analysis.context import group_signals
from ..analysis.features import feature_table, snapshot
from ..calendars import calendar_for
from ..clock import utc_iso
from ..data.store import load_series, preferred_provider
from ..registry import AssetKey
from .base import Evidence

DEFAULT_MODULES = ("technical", "quantitative", "market_context", "news_event", "trader_pattern")


def _series(conn, key, provider_order):
    provider = preferred_provider(conn, key.asset_id, provider_order)
    if provider is None:
        return None, []
    return provider, load_series(conn, key.asset_id, provider)


def technical(conn, key: AssetKey, as_of: datetime, horizon: int, provider_order) -> Evidence:
    provider, bars = _series(conn, key, provider_order)
    base = dict(module="technical", asset_id=key.asset_id, as_of=as_of, horizon=horizon,
                provenance={"provider": provider, "bars": len(bars), "synthetic": any(b.is_synthetic for b in bars)})
    if len(bars) < 60:
        return Evidence(status="insufficient", note=f"{len(bars)} bars; need 60", **base)
    table = feature_table(bars, 252 if key.asset_class == "stock" else 365)
    snap = snapshot(bars, table, len(bars) - 1)
    signals = group_signals(snap)
    bullish = [s for s in signals if s.direction == "bullish"]
    bearish = [s for s in signals if s.direction == "bearish"]
    direction = "bullish" if len(bullish) > len(bearish) else "bearish" if len(bearish) > len(bullish) else "neutral"
    return Evidence(
        status="ok", direction=direction,
        evidence=[f"[{s.group}] {s.summary}" for s in bullish],
        counter_evidence=[f"[{s.group}] {s.summary}" for s in bearish],
        uncertainty=f"{len(signals)} correlated groups; not independent evidence",
        **base)


def quantitative(conn, key: AssetKey, as_of: datetime, horizon: int, provider_order) -> Evidence:
    provider, bars = _series(conn, key, provider_order)
    base = dict(module="quantitative", asset_id=key.asset_id, as_of=as_of, horizon=horizon,
                provenance={"provider": provider, "bars": len(bars)})
    if len(bars) < 120:
        return Evidence(status="insufficient", note=f"{len(bars)} bars; need 120", **base)
    closes = [b.close for b in bars]
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))][-250:]
    wins = [r for r in rets if r > 0]
    up_freq = len(wins) / len(rets)
    back = bars[-1 - horizon] if len(bars) > horizon else None
    persistence = None if back is None else closes[-1] / back.close - 1
    direction = "bullish" if persistence is not None and persistence > 0 else "bearish" if persistence is not None else "neutral"
    return Evidence(
        status="ok", direction=direction,
        evidence=[f"{up_freq:.1%} of last {len(rets)} daily returns were positive (sample {len(rets)})"]
        + ([f"trailing {horizon}-period return {persistence:+.2%}"] if persistence is not None else []),
        counter_evidence=[f"median daily return {median(rets):+.4%}"] if rets else [],
        uncertainty="historical frequency only; no calibrated probability",
        **base)


def market_context(conn, key: AssetKey, as_of: datetime, horizon: int, provider_order) -> Evidence:
    base = dict(module="market_context", asset_id=key.asset_id, as_of=as_of, horizon=horizon,
                provenance={"peers": "same asset class, active watchlist"})
    peers = [r[0] for r in conn.execute(
        "SELECT asset_id FROM assets WHERE status='active' AND asset_class=? AND asset_id<>?",
        (key.asset_class, key.asset_id))]
    own = conn.execute("SELECT close FROM observations WHERE asset_id=? AND session_date=(SELECT max(session_date)"
                       " FROM observations WHERE asset_id=?)", (key.asset_id, key.asset_id)).fetchone()
    if own is None or not peers:
        return Evidence(status="insufficient", note="no peer data in the same asset class", **base)
    rets = {}
    for pid in peers:
        rows = conn.execute("SELECT close FROM observations WHERE asset_id=? ORDER BY session_date DESC LIMIT 21",
                            (pid,)).fetchall()
        if len(rows) == 21:
            rets[pid] = rows[0][0] / rows[-1][0] - 1
    own_rows = conn.execute("SELECT close FROM observations WHERE asset_id=? ORDER BY session_date DESC LIMIT 21",
                            (key.asset_id,)).fetchall()
    if len(own_rows) != 21 or not rets:
        return Evidence(status="insufficient", note="peers lack 20-session history", **base)
    own_r = own_rows[0][0] / own_rows[-1][0] - 1
    rel = own_r - median(rets.values())
    d = "bullish" if rel > 0.02 else "bearish" if rel < -0.02 else "neutral"
    return Evidence(status="ok", direction=d,
                    evidence=[f"20-session return {own_r:+.2%} vs peer median {median(rets.values()):+.2%}"],
                    counter_evidence=[] if abs(rel) < 0.05 else [],
                    uncertainty=f"{len(rets)} peers; benchmark is the watchlist, not an index",
                    **base)


def news_event(conn, key: AssetKey, as_of: datetime, horizon: int, provider_order) -> Evidence:
    return Evidence(module="news_event", asset_id=key.asset_id, as_of=as_of, horizon=horizon,
                    status="unavailable", direction="unknown",
                    provenance={"source": "none"},
                    note="no verified, permitted news/event provider is configured; module inactive")


def trader_pattern(conn, key: AssetKey, as_of: datetime, horizon: int, provider_order) -> Evidence:
    rows = conn.execute("SELECT trader_id, payload_json, feature_status FROM trader_studies"
                        " ORDER BY created_at DESC LIMIT 20").fetchall()
    base = dict(module="trader_pattern", asset_id=key.asset_id, as_of=as_of, horizon=horizon,
                provenance={"trader_studies": len(rows)})
    if not rows:
        return Evidence(status="unavailable", note="no trader data imported (manual selection only)", **base)
    inactive = [r for r in rows if r["feature_status"] == "inactive"]
    top = json.loads(rows[0]["payload_json"])
    return Evidence(
        status="inactive", direction="unknown",
        evidence=[f"imported trader {r['trader_id']} has {json.loads(r['payload_json']).get('closed_trades', 0)} closed trades"
                  for r in rows[:3]],
        counter_evidence=["derived trader features are inactive until independently validated"],
        uncertainty="selection bias: only manually chosen traders, incomplete histories",
        note=f"{len(inactive)} of {len(rows)} studies not validated; not used in forecasts",
        untrusted=False, **base)


MODULE_FUNCS = {
    "technical": technical, "quantitative": quantitative, "market_context": market_context,
    "news_event": news_event, "trader_pattern": trader_pattern,
}


def run_modules(conn, keys, as_of: datetime, horizon: int, modules=DEFAULT_MODULES,
                provider_order=("fixture",)) -> list[Evidence]:
    out = []
    for key in keys:
        for name in modules:
            fn = MODULE_FUNCS.get(name)
            if fn is None:
                continue
            try:
                out.append(fn(conn, key, as_of, horizon, provider_order))
            except Exception as exc:  # a module must never stop the others
                out.append(Evidence(module=name, asset_id=key.asset_id, as_of=as_of, horizon=horizon,
                                    status="unavailable", note=f"module error: {type(exc).__name__}"))
    return out


def store_notes(conn, run_id: str, notes: list[Evidence], now: datetime) -> None:
    for n in notes:
        conn.execute(
            "INSERT INTO research_notes (run_id, module, asset_id, as_of, horizon, status, direction,"
            " payload_json, untrusted, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run_id, n.module, n.asset_id, utc_iso(n.as_of), n.horizon, n.status, n.direction,
             json.dumps(n.to_payload(), sort_keys=True), int(n.untrusted), utc_iso(now)))


__all__ = ["DEFAULT_MODULES", "MODULE_FUNCS", "run_modules", "store_notes", "calendar_for"]
