"""`mi data …` and `mi providers` commands."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

from .calendars import calendar_for
from .data.corporate_actions import all_actions, coverage, effective_actions, import_actions
from .data.ingest import ingest, route_assets
from .data.manual_import import ImportRefused, import_csv, inspect_csv
from .data.store import assess_freshness, load_series, preferred_provider
from .errors import InvalidAssetError
from .providers import REGISTERED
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
    if a.provider and a.provider not in ctx.config.providers.enabled:
        print(f"error: provider {a.provider!r} is not enabled in config", file=sys.stderr)
        return 4
    keys = _keys(ctx, a.asset)
    enabled = (a.provider,) if a.provider else ctx.config.providers.enabled
    groups, unrouted = route_assets(ctx.conn, keys, enabled)
    reports, lines = [], []
    for provider, batch in groups:
        report = ingest(ctx.conn, provider, batch, ctx.clock, start=_date(a.start), end=_date(a.end),
                        attempts=ctx.config.data.fetch_attempts)
        d = report.to_dict()
        reports.append(d)
        lines.append(f"ingest run {d['run_id']} [{d['provider']}] {d['status']}: {d['assets']} assets, "
                     f"{d['received']} rows received, {d['inserted']} inserted, {d['duplicates']} duplicate, "
                     f"{d['rejected']} rejected" + "".join(f"\n  {k}: {v}" for k, v in d["errors"].items()))
    if unrouted:
        lines.append(f"no enabled provider serves: {', '.join(unrouted)}")
    ctx.emit(reports[0] if len(reports) == 1 and not unrouted else {"runs": reports, "unrouted": unrouted},
             "\n".join(lines) or "nothing to ingest")
    ok = reports and all(r["status"] in ("ok", "partial") for r in reports)
    return 0 if ok and not unrouted else 11


def cmd_quotes(ctx) -> int:
    """Refresh the latest venue marks (live/delayed/stale) and print them. Not daily bars."""
    from .data.quotes import latest_quotes, refresh_quotes

    now = ctx.clock.now()
    stored = 0 if ctx.args.no_refresh else refresh_quotes(ctx.conn, ctx.config.providers.enabled, {}, now)
    quotes = latest_quotes(ctx.conn, now)
    lines = [f"{stored} quotes refreshed" if not ctx.args.no_refresh else "stored quotes (not refreshed)"]
    for aid, q in sorted(quotes.items()):
        detail = json.loads(q["detail_json"] or "{}")
        lines.append(f"  {aid:<34} {q['price']:>14,.6g}  {q['state']:<11} {q['observed_at']}  "
                     f"{detail.get('pricing', '')}")
    ctx.emit({"refreshed": stored, "quotes": quotes}, "\n".join(lines))
    return 0


def cmd_import_csv(ctx) -> int:
    a = ctx.args
    key = AssetKey.from_id(a.asset)
    _keys(ctx, [key.asset_id])
    try:
        report = import_csv(ctx.conn, Path(a.file), key, a.source, a.permitted, ctx.clock,
                            exported_on=a.exported_on, adjustment=a.adjustment)
    except ImportRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    d = report.to_dict()
    ctx.emit(d, f"import run {d['run_id']} {d['status']}: {d['inserted']} inserted, "
                f"{d['duplicates']} duplicate, {d['rejected']} rejected (historical, source: {a.source})"
                + "".join(f"\n  {k}: {v}" for k, v in d["errors"].items()))
    return 0 if report.status in ("ok", "partial") else 11


def cmd_import_actions(ctx) -> int:
    a = ctx.args
    key = AssetKey.from_id(a.asset)
    _keys(ctx, [key.asset_id])
    try:
        d = import_actions(ctx.conn, Path(a.file), key, a.source, a.permitted, a.covers_from, a.covers_to,
                           ctx.clock)
    except ImportRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    ctx.emit(d, f"actions import {d['import_id']} for {d['asset_id']} (source: {a.source}): {d['rows']} rows, "
                f"{d['inserted']} inserted, {d['duplicate']} duplicate, {d['corrected']} corrected; "
                f"declared coverage {d['covers'][0]} to {d['covers'][1]}")
    return 0


def _action_dict(act, superseded: bool) -> dict:
    return {"id": act.id, "type": act.action_type, "ex_date": str(act.ex_date), "ratio": act.ratio,
            "amount": act.amount, "currency": act.currency, "price_factor": act.price_factor,
            "description": act.description, "source": act.source, "supersedes": act.supersedes,
            "superseded": superseded, "label": act.label()}


def cmd_actions(ctx) -> int:
    key = AssetKey.from_id(ctx.args.asset_id)
    effective = effective_actions(ctx.conn, key.asset_id)
    live = {x.id for x in effective}
    everything = all_actions(ctx.conn, key.asset_id)
    windows = [(str(x), str(y)) for x, y in coverage(ctx.conn, key.asset_id)]
    payload = {"asset_id": key.asset_id,
               "actions": [_action_dict(x, x.id not in live) for x in everything],
               "coverage": [{"from": x, "to": y} for x, y in windows]}
    lines = [f"corporate actions for {key.asset_id}"]
    for x in everything:
        mark = "" if x.id in live else "  [superseded]"
        detail = (f"price factor {x.price_factor:g}" if x.price_factor is not None
                  else "price factor unknown" if x.affects_price else "no price adjustment")
        lines.append(f"  {x.label()}: {detail}{mark}"
                     + (f" - {x.description}" if x.description else "") + f" (source: {x.source})")
    if not everything:
        lines.append("  no records")
    lines.append("declared coverage: " + (", ".join(f"{x} to {y}" for x, y in windows) or "none"))
    ctx.emit(payload, "\n".join(lines))
    return 0


def cmd_manifest(ctx) -> int:
    from .data.manifest import build_manifest

    a = ctx.args
    ids = [k.asset_id for k in _keys(ctx, a.asset)] if a.asset else None
    m = build_manifest(ctx.conn, ctx.clock.now(), ids)
    if a.out:
        Path(a.out).write_text(json.dumps(m, indent=2, sort_keys=True) + "\n")
    s = m["summary"]
    lines = [f"dataset manifest digest {m['digest']}", f"calendar version {m['calendar_version']}",
             "summary: " + ", ".join(f"{k} {v}" for k, v in s.items())]
    for e in m["series"]:
        c, el = e["coverage"], e["eligibility"]
        verdict = "eligible" if el["validated_evaluation"] else "blocked: " + "; ".join(el["blockers"])
        lines.append(f"  {e['asset_id']} [{e['provider']}] {e['data_status']} adjustment={e['adjustment']} "
                     f"bars={c['bars']} {c['first']}..{c['last']} {verdict}; "
                     f"point-in-time: {'yes' if e['point_in_time']['suitable'] else 'no'}")
    for u in m["unavailable"]:
        lines.append(f"  {u['asset_id']} unavailable: {u['reason']}")
    lines.append("Synthetic or blocked series cannot support validated evaluation or claims of skill.")
    if a.out:
        lines.append(f"manifest written to {a.out}")
    ctx.emit(m, "\n".join(lines))
    return 0


def _quality_text(q: dict) -> str:
    g, st, su = q["gaps"], q["stale"], q["suspicious"]
    first = ", ".join(g["dates"][:5]) + (" ..." if len(g["dates"]) > 5 else "")
    pca = ", ".join(f"{x['session_date']} (ratio {x['ratio']:g})" for x in su["possible_corporate_action"])
    corr = ", ".join(f"{c['session_date']} {c['stored_close']:g}->{c['corrected_close']:g}"
                     for c in q["corrections"])
    rej = ", ".join(f"{k}: {v}" for k, v in sorted(q["rejections"].items()))
    return "\n".join([
        f"{q['asset_id']} [{q['provider']}] {q['data_status']} adjustment={q['adjustment']} "
        f"bars={q['bars']} {q['first']}..{q['last']}",
        f"  gaps: {g['count']}" + (f" (first: {first})" if g["count"] else ""),
        f"  unverified calendar days: {q['unverified_days']}",
        f"  duplicate rejections: {q['duplicate_rejections']}",
        f"  corrections: {len(q['corrections'])}" + (f" ({corr})" if corr else ""),
        f"  stale: {st['behind_sessions']} sessions behind, {len(st['repeated_bars'])} repeated bars",
        f"  suspicious: {len(su['outlier_return'])} outlier returns, {len(su['zero_volume'])} zero-volume bars, "
        f"{len(su['possible_corporate_action'])} possible corporate actions"
        + (f" ({pca})" if pca else ""),
        "  rejections: " + (rej or "none")])


def cmd_quality(ctx) -> int:
    from .data.quality import quality_report

    ids = [k.asset_id for k in _keys(ctx, ctx.args.asset)] if ctx.args.asset else None
    rows = quality_report(ctx.conn, ctx.clock.now(), ids)
    ctx.emit(rows, "\n".join(_quality_text(q) for q in rows) if rows else "no stored series")
    return 0


def cmd_inspect_csv(ctx) -> int:
    a = ctx.args
    key = AssetKey.from_id(a.asset)
    try:
        r = inspect_csv(ctx.conn, Path(a.file), key, ctx.clock.now(), ctx.config.providers.enabled)
    except ImportRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    lines = [f"dry run for {r['asset_id']} — nothing was stored",
             f"file {r['file']} ({r['bytes']} bytes, sha256 {r['sha256'][:16]}…)"]
    if r["error"]:
        lines.append(f"cannot import: {r['error']}")
    else:
        lines.append(f"{r['rows']} rows, {r['first']} to {r['last']}: {r['valid']} valid, "
                     f"{len(r['would_reject'])} would be rejected, {len(r['gaps'])} missing "
                     f"{r['calendar']} sessions inside the range")
        lines += [f"  reject {x['session_date']}: {x['reason']}" for x in r["would_reject"][:10]]
        if r["gaps"]:
            lines.append("  missing: " + ", ".join(r["gaps"][:10]) + (" …" if len(r["gaps"]) > 10 else ""))
    lines.append(f"dates: {r['date_convention']}")
    lo, hi = r["calendar_range"]
    lines.append(f"calendar {r['calendar']}: {r['calendar_status']}"
                 + (f", verified {lo} to {hi}" if lo else "")
                 + (f"; {r['unverified_days']} weekdays in the file's range are unconfirmed"
                    " (kept, flagged, no gap check)" if r["unverified_days"] else ""))
    if r["outranked_by"]:
        lines.append(f"note: {r['outranked_by']} data already exists for this asset and is preferred "
                     "over manual data in analysis")
    if r["manual_sources"]:
        lines.append(f"note: existing manual data comes from {', '.join(map(repr, r['manual_sources']))};"
                     " a different --source will be refused")
    if r["note"]:
        lines.append(f"note: {r['note']}")
    ctx.emit(r, "\n".join(lines))
    return 7 if r["error"] else 0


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
            "calendar_version": f.calendar_version, "unverified_days": f.unverified_days,
        })
    header = f"as of {now.isoformat(timespec='minutes')} (UTC)"
    lines = [f"{r['asset_id']:<28} {str(r['provider']):<8} {str(r['data_status']):<10} {r['freshness']:<11}"
             f" last={r['latest_session']} ({r['observed_at_local']}) behind={r['sessions_behind']}"
             f" gaps60={len(r['missing_recent'])} rejected={r['rejections']}"
             + (f" calendar-unverified days={r['unverified_days']} (gaps not assessed)" if r["unverified_days"] else "")
             for r in rows]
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


def cmd_calendars(ctx) -> int:
    from . import calendars

    rows = calendars.coverage()
    lines = [f"calendar version {calendars.calendar_version()}"]
    for r in rows:
        rng = f"{r['verified_from']} to {r['verified_to']}" if r["verified_from"] else (
            "continuous" if r["calendar"].startswith("CRYPTO") else "no verified dates")
        lines.append(f"{r['calendar']:<11} {r['status']:<10} {rng:<26} {r['hours']:<20}"
                     f" early closes {len(r['early_closes'])}\n            {r['note']}\n            source: {r['source']}")
    lines.append("Unknown dates are never treated as sessions: forecasts abstain there.")
    ctx.emit(rows, "\n".join(lines))
    return 0


def register(sub) -> None:
    sub.add_parser("calendars", help="calendar coverage, sources and limitations").set_defaults(fn=cmd_calendars)
    sub.add_parser("providers", help="provider status and verification notes").set_defaults(fn=cmd_providers)
    data = sub.add_parser("data", help="market data ingestion and inspection").add_subparsers(dest="sub", required=True)
    ing = data.add_parser("ingest", help="incremental fetch for watchlist assets")
    ing.add_argument("--provider")
    ing.add_argument("--asset", action="append", help="asset id (repeatable); default: whole watchlist")
    ing.add_argument("--start", help="YYYY-MM-DD (forces a range fetch)")
    ing.add_argument("--end", help="YYYY-MM-DD")
    ing.set_defaults(fn=cmd_ingest)
    qt = data.add_parser("quotes", help="refresh and show the latest venue marks (live/delayed/stale)")
    qt.add_argument("--no-refresh", action="store_true", help="show stored quotes without a network call")
    qt.set_defaults(fn=cmd_quotes)
    imp = data.add_parser("import-csv", help="import a user-provided daily OHLCV CSV")
    imp.add_argument("file")
    imp.add_argument("--asset", required=True)
    imp.add_argument("--source", required=True, help="where the data came from (recorded as provenance)")
    imp.add_argument("--permitted", action="store_true", help="confirm you may store this data")
    imp.add_argument("--exported-on", type=date.fromisoformat, help="YYYY-MM-DD the file was downloaded")
    imp.add_argument("--adjustment", choices=["none", "split", "split_dividend"],
                     help="how the file's prices are adjusted (required unless the file has an adjustment column)")
    imp.set_defaults(fn=cmd_import_csv)
    ins = data.add_parser("inspect-csv", help="dry run: check a CSV before importing (stores nothing)")
    ins.add_argument("file")
    ins.add_argument("--asset", required=True)
    ins.set_defaults(fn=cmd_inspect_csv)
    ia = data.add_parser("import-actions", help="import user-supplied corporate actions for a stock",
                         description="Coverage is the period the file fully covers: you state it lists every "
                                     "action in that period. A header-only file states 'no actions'.")
    ia.add_argument("file")
    ia.add_argument("--asset", required=True)
    ia.add_argument("--source", required=True, help="where the records came from (recorded as provenance)")
    ia.add_argument("--permitted", action="store_true", help="confirm you may store these records")
    ia.add_argument("--covers-from", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    ia.add_argument("--covers-to", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    ia.set_defaults(fn=cmd_import_actions)
    ac = data.add_parser("actions", help="recorded corporate actions and declared coverage for an asset")
    ac.add_argument("asset_id")
    ac.set_defaults(fn=cmd_actions)
    mf = data.add_parser("manifest", help="dataset manifest: provenance, coverage and eligibility per series")
    mf.add_argument("--asset", action="append", help="asset id (repeatable); default: whole watchlist")
    mf.add_argument("--out", help="write the full manifest JSON to this file")
    mf.set_defaults(fn=cmd_manifest)
    ql = data.add_parser("quality", help="data-quality report per series")
    ql.add_argument("--asset", action="append", help="asset id (repeatable); default: whole watchlist")
    ql.set_defaults(fn=cmd_quality)
    st = data.add_parser("status", help="freshness, gaps and errors per asset")
    st.add_argument("--asset", action="append")
    st.set_defaults(fn=cmd_status)
    sh = data.add_parser("show", help="recent bars and rejections for one asset")
    sh.add_argument("asset_id")
    sh.add_argument("--provider")
    sh.add_argument("--limit", type=int, default=10)
    sh.set_defaults(fn=cmd_show)
