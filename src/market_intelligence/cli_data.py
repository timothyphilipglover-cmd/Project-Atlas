"""`mi data …` and `mi providers` commands."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

from .calendars import calendar_for
from .data.ingest import ingest
from .data.store import assess_freshness, load_series, preferred_provider
from .errors import InvalidAssetError
from .providers import REGISTERED, get_provider
from .providers.manual_csv import ManualCsvProvider
from .registry import AssetKey


def _keys(ctx, ids):
    repo = ctx.repo()
    if ids:
        keys = [AssetKey.from_id(i) for i in ids]
        active = {a.asset_id for a in repo.list()}
        for k in keys:
            if k.asset_id not in active:
                raise InvalidAssetError("asset_id", k.asset_id, "not on the active watchlist")
        return keys
    return [AssetKey.from_id(a.asset_id) for a in repo.list()]


def _date(text):
    return date.fromisoformat(text) if text else None


def cmd_providers(ctx) -> int:
    rows = []
    for name, cls in REGISTERED.items():
        info = cls().info()
        state = ctx.conn.execute("SELECT * FROM provider_state WHERE provider=?", (name,)).fetchone()
        rows.append({
            "provider": name, "enabled": name in ctx.config.providers.enabled, "state": info.state,
            "data_status": info.data_status, "note": info.note,
            "last_success_at": state["last_success_at"] if state else None,
            "last_error": state["last_error"] if state else None,
            "requests_total": state["requests_total"] if state else 0,
        })
    ctx.emit(rows, "\n".join(
        f"{r['provider']:<8} enabled={str(r['enabled']).lower():<5} {r['state']:<10} {r['data_status']:<10}"
        f" last_ok={r['last_success_at'] or '-'}\n         {r['note']}" for r in rows))
    return 0


def cmd_ingest(ctx) -> int:
    a = ctx.args
    name = a.provider or ctx.config.providers.enabled[0]
    if name not in ctx.config.providers.enabled:
        print(f"error: provider {name!r} is not enabled in config", file=sys.stderr)
        return 4
    provider = get_provider(name)
    keys = _keys(ctx, a.asset)
    report = ingest(ctx.conn, provider, keys, ctx.clock, start=_date(a.start), end=_date(a.end),
                    attempts=ctx.config.data.fetch_attempts)
    d = report.to_dict()
    ctx.emit(d, f"ingest run {d['run_id']} [{d['provider']}] {d['status']}: {d['assets']} assets, "
                f"{d['received']} rows received, {d['inserted']} inserted, {d['duplicates']} duplicate, "
                f"{d['rejected']} rejected"
                + "".join(f"\n  {k}: {v}" for k, v in d["errors"].items()))
    return 0 if report.status in ("ok", "partial") else 11


def cmd_import_csv(ctx) -> int:
    a = ctx.args
    key = AssetKey.from_id(a.asset)
    _keys(ctx, [key.asset_id])
    if not a.permitted:
        print("Manual imports require --permitted: confirm you are allowed to store this data "
              "(provider terms / your own export).", file=sys.stderr)
        return 3
    provider = ManualCsvProvider(Path(a.file), key, a.source)
    report = ingest(ctx.conn, provider, [key], ctx.clock, start=date(1900, 1, 1),
                    provenance={"file": Path(a.file).name, "source": a.source, "permitted_by_user": True})
    d = report.to_dict()
    ctx.emit(d, f"import run {d['run_id']} {d['status']}: {d['inserted']} inserted, "
                f"{d['duplicates']} duplicate, {d['rejected']} rejected"
                + "".join(f"\n  {k}: {v}" for k, v in d["errors"].items()))
    return 0 if report.status in ("ok", "partial") else 11


def cmd_status(ctx) -> int:
    now = ctx.clock.now()
    rows = []
    for key in _keys(ctx, ctx.args.asset):
        f = assess_freshness(ctx.conn, key, now, ctx.config.providers.enabled,
                             ctx.config.data.stale_after_periods)
        cal = calendar_for(key.asset_class, key.venue)
        rejected = ctx.conn.execute(
            "SELECT count(*) FROM ingest_rejections WHERE asset_id=?", (key.asset_id,)).fetchone()[0]
        local = f.latest_observed_at.astimezone(cal.zone).strftime("%Y-%m-%d %H:%M %Z") if f.latest_observed_at else "-"
        rows.append({
            "asset_id": key.asset_id, "provider": f.provider, "data_status": f.data_status,
            "freshness": f.state, "latest_session": str(f.latest_session or "-"),
            "observed_at_utc": f.latest_observed_at.isoformat() if f.latest_observed_at else None,
            "observed_at_local": local, "expected_session": str(f.expected_session),
            "sessions_behind": f.sessions_behind, "missing_recent": [str(d) for d in f.missing_recent],
            "rejections": rejected, "calendar": f.calendar, "calendar_note": f.calendar_note,
        })
    header = f"as of {now.isoformat(timespec='minutes')} (UTC)"
    lines = [f"{r['asset_id']:<28} {str(r['provider']):<8} {str(r['data_status']):<10} {r['freshness']:<11}"
             f" last={r['latest_session']} ({r['observed_at_local']}) behind={r['sessions_behind']}"
             f" gaps60={len(r['missing_recent'])} rejected={r['rejections']}" for r in rows]
    ctx.emit(rows, "\n".join([header, *lines]) if rows else "watchlist is empty")
    return 0


def cmd_show(ctx) -> int:
    key = AssetKey.from_id(ctx.args.asset_id)
    provider = ctx.args.provider or preferred_provider(ctx.conn, key.asset_id, ctx.config.providers.enabled)
    bars = load_series(ctx.conn, key.asset_id, provider, ctx.clock.now()) if provider else []
    bars = bars[-ctx.args.limit:]
    rejections = ctx.conn.execute(
        "SELECT session_date, reason, created_at FROM ingest_rejections WHERE asset_id=?"
        " ORDER BY id DESC LIMIT 10", (key.asset_id,)).fetchall()
    payload = {
        "asset_id": key.asset_id, "provider": provider,
        "bars": [{"session_date": str(b.session_date), "observed_at": b.observed_at.isoformat(),
                  "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume,
                  "data_status": b.data_status, "flags": b.quality_flags} for b in bars],
        "recent_rejections": [dict(r) for r in rejections],
    }
    text = [f"{key.asset_id} via {provider or 'no data'}"
            + (" — SYNTHETIC demo data, not market prices" if bars and bars[0].is_synthetic else "")]
    text += [f"{b.session_date} o={b.open:.4f} h={b.high:.4f} l={b.low:.4f} c={b.close:.4f}"
             f" v={b.volume:.0f} {b.data_status} {b.quality_flags}" for b in bars]
    if rejections:
        text.append("recent rejections:")
        text += [f"  {r['session_date']}: {r['reason']}" for r in rejections]
    ctx.emit(payload, "\n".join(text))
    return 0


def register(sub) -> None:
    sub.add_parser("providers", help="provider status and verification notes").set_defaults(fn=cmd_providers)
    data = sub.add_parser("data", help="market data ingestion and inspection").add_subparsers(dest="sub", required=True)
    ing = data.add_parser("ingest", help="incremental fetch for watchlist assets")
    ing.add_argument("--provider")
    ing.add_argument("--asset", action="append", help="asset id (repeatable); default: whole watchlist")
    ing.add_argument("--start", help="YYYY-MM-DD (forces a range fetch)")
    ing.add_argument("--end", help="YYYY-MM-DD")
    ing.set_defaults(fn=cmd_ingest)
    imp = data.add_parser("import-csv", help="import a user-provided daily OHLCV CSV")
    imp.add_argument("file")
    imp.add_argument("--asset", required=True)
    imp.add_argument("--source", required=True, help="where the data came from (recorded as provenance)")
    imp.add_argument("--permitted", action="store_true", help="confirm you may store this data")
    imp.set_defaults(fn=cmd_import_csv)
    st = data.add_parser("status", help="freshness, gaps and errors per asset")
    st.add_argument("--asset", action="append")
    st.set_defaults(fn=cmd_status)
    sh = data.add_parser("show", help="recent bars and rejections for one asset")
    sh.add_argument("asset_id")
    sh.add_argument("--provider")
    sh.add_argument("--limit", type=int, default=10)
    sh.set_defaults(fn=cmd_show)
