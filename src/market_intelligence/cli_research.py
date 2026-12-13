"""`mi research`, `mi traders`, `mi ai` commands."""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone

from .cli_data import _keys
from .clock import utc_iso
from .analysis.instruments import instrument_type_for, periods_per_year
from .optional.ai import AIAdapters
from .research import traders
from .research.modules import run_modules, store_notes


def cmd_research_run(ctx) -> int:
    a = ctx.args
    keys = _keys(ctx, a.asset)
    as_of = ctx.clock.now()
    notes = run_modules(ctx.conn, keys, as_of, a.horizon, tuple(ctx.config.research.modules),
                        ctx.config.providers.enabled)
    run_id = "rs_" + hashlib.sha256(f"{utc_iso(as_of)}|{len(notes)}|{datetime.now()}".encode()).hexdigest()[:14]
    store_notes(ctx.conn, run_id, notes, datetime.now(timezone.utc))
    counts: dict[str, int] = {}
    for n in notes:
        counts[n.status] = counts.get(n.status, 0) + 1
    ctx.emit({"run_id": run_id, "notes": len(notes), "status": counts},
             f"research run {run_id}: {len(notes)} evidence records {counts}"
             + ("\nnews_event is unavailable (no verified permitted source); trader_pattern stays "
                "inactive until validated" if any(n.module == "news_event" for n in notes) else ""))
    return 0


def cmd_research_show(ctx) -> int:
    rows = ctx.conn.execute(
        "SELECT * FROM research_notes" + (" WHERE asset_id=?" if ctx.args.asset else "")
        + " ORDER BY id DESC LIMIT ?",
        ([ctx.args.asset] if ctx.args.asset else []) + [ctx.args.limit]).fetchall()
    out = []
    for r in rows:
        p = json.loads(r["payload_json"])
        out.append({"module": r["module"], "asset": r["asset_id"], "as_of": r["as_of"],
                    "status": r["status"], "direction": r["direction"],
                    "evidence": p.get("evidence", []), "counter_evidence": p.get("counter_evidence", []),
                    "uncertainty": p.get("uncertainty"), "untrusted": bool(r["untrusted"])})
    lines = [f"{o['asset']:<28} {o['module']:<15} {o['status']:<12} {o['direction'] or '-':<8}"
             f" {len(o['evidence'])} evidence / {len(o['counter_evidence'])} counter" for o in out]
    ctx.emit(out, "\n".join(lines) or "no research notes yet — run `mi research run`")
    return 0


def cmd_traders_import(ctx) -> int:
    a = ctx.args
    try:
        rep = traders.import_trades(ctx.conn, a.file, a.source, a.permitted, ctx.clock.now())
    except PermissionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    ctx.emit(rep, f"imported {rep['accepted']} trades ({rep['rejected']} rejected) from {a.file}\n"
                  f"WARNING: {rep['warning']}")
    return 0


def cmd_traders_list(ctx) -> int:
    rows = traders.list_traders(ctx.conn)
    ctx.emit(rows, "\n".join(f"{r['trader_id']:<24} {r['trades']} trades ({r['closed']} closed)"
                             for r in rows) or "no traders imported (manual selection only)")
    return 0


def cmd_traders_study(ctx) -> int:
    p = traders.study(ctx.conn, ctx.args.trader_id, ctx.clock.now())
    ctx.emit(p, json.dumps(p, indent=2) + "\nWARNING: " + p["selection_bias_warning"])
    return 0


def cmd_traders_validate(ctx) -> int:
    if not ctx.args.approve:
        print("Derived trader features stay inactive until independently validated; "
              "re-run with --approve to mark this study validated.", file=sys.stderr)
        return 3
    traders.set_feature_status(ctx.conn, ctx.args.trader_id, True, ctx.args.note)
    ctx.emit({"trader_id": ctx.args.trader_id, "feature_status": "validated"}, "study marked validated")
    return 0


def cmd_ai_status(ctx) -> int:
    adapters = AIAdapters(ctx.config.ai)
    st = adapters.status()
    if ctx.config.ai.ollama_enabled:
        ok, note = adapters.ollama_available()
        st["ollama"]["reachable"] = ok
        st["ollama"]["probe"] = note
    used = ctx.conn.execute("SELECT provider, day, calls FROM ai_usage ORDER BY day DESC LIMIT 5").fetchall()
    st["recent_usage"] = [dict(r) for r in used]
    ctx.emit(st, json.dumps(st, indent=2))
    return 0


def cmd_ai_draft(ctx) -> int:
    from .analysis.context import group_signals
    from .analysis.features import feature_table, snapshot
    from .data.store import load_series, preferred_provider
    from .registry import AssetKey

    key = AssetKey.from_id(ctx.args.asset)
    provider = preferred_provider(ctx.conn, key.asset_id, ctx.config.providers.enabled)
    if provider is None:
        print("error: no observations for this asset; run `mi data ingest` first", file=sys.stderr)
        return 9
    bars = load_series(ctx.conn, key.asset_id, provider)
    table = feature_table(bars, periods_per_year(
        key.asset_class, key.venue, instrument_type_for(ctx.conn, key)))
    snap = snapshot(bars, table, len(bars) - 1)
    evidence = [s.summary for s in group_signals(snap)]
    adapters = AIAdapters(ctx.config.ai)
    res = adapters.draft(ctx.conn, key.asset_id, ctx.args.horizon, evidence, ctx.clock.now())
    ctx.emit({"status": res.status, "provider": res.provider, "note": res.note, "payload": res.payload},
             f"{res.provider}: {res.status} — {res.note}"
             + (f"\nuntrusted draft: {json.dumps(res.payload)}" if res.payload else ""))
    return 0 if res.status in ("ok", "disabled", "skipped", "unavailable") else 7


def register(sub) -> None:
    rs = sub.add_parser("research", help="independent evidence modules").add_subparsers(dest="sub", required=True)
    run = rs.add_parser("run")
    run.add_argument("--asset", action="append")
    run.add_argument("--horizon", type=int, default=3, choices=[1, 2, 3, 4, 5])
    run.set_defaults(fn=cmd_research_run)
    show = rs.add_parser("show")
    show.add_argument("--asset")
    show.add_argument("--limit", type=int, default=30)
    show.set_defaults(fn=cmd_research_show)

    tr = sub.add_parser("traders", help="manual trader research (no copying)").add_subparsers(dest="sub", required=True)
    imp = tr.add_parser("import", help="import a user-provided trades CSV")
    imp.add_argument("file")
    imp.add_argument("--source", required=True)
    imp.add_argument("--permitted", action="store_true")
    imp.set_defaults(fn=cmd_traders_import)
    tr.add_parser("list").set_defaults(fn=cmd_traders_list)
    from .cli_atlas import register_trader_extras

    register_trader_extras(tr)
    st = tr.add_parser("study")
    st.add_argument("trader_id")
    st.set_defaults(fn=cmd_traders_study)
    va = tr.add_parser("validate", help="activate derived features after independent validation")
    va.add_argument("trader_id")
    va.add_argument("--note", default="validated by user")
    va.add_argument("--approve", action="store_true")
    va.set_defaults(fn=cmd_traders_validate)

    ai = sub.add_parser("ai", help="optional AI (off by default)").add_subparsers(dest="sub", required=True)
    ai.add_parser("status").set_defaults(fn=cmd_ai_status)
    dr = ai.add_parser("draft", help="one bounded research draft for one asset")
    dr.add_argument("asset")
    dr.add_argument("--horizon", type=int, default=3, choices=[1, 2, 3, 4, 5])
    dr.set_defaults(fn=cmd_ai_draft)
