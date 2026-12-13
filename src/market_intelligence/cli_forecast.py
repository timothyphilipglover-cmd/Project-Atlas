"""`mi analyze` and `mi forecast …` commands."""

from __future__ import annotations

import json

from .forecasts.engine import AnalysisSettings, analyze
from .forecasts.store import latest_forecasts, revise

from .cli_data import _keys


def cmd_analyze(ctx) -> int:
    settings = AnalysisSettings.from_config(ctx.config)
    keys = _keys(ctx, ctx.args.asset)
    positions = {r[0] for r in ctx.conn.execute(
        "SELECT DISTINCT asset_id FROM sim_positions WHERE status='open'")} if _has_table(ctx.conn, "sim_positions") else set()
    report = analyze(ctx.conn, keys, ctx.clock.now(), settings, positions=positions,
                     kind="backtest" if ctx.args.kind == "backtest" else "manual")
    d = report.to_dict()
    ctx.emit(d, f"run {d['run_id']} at {d['as_of']}: {d['created']} forecasts stored, "
                f"{d['existing']} already present; states {d['states']}"
                + (f"; candidates {len(d['candidates'])}" if d["candidates"] else "")
                + (f"; abstained (no observations/insufficient): {len(d['abstained'])}"
                   if d["abstained"] else ""))
    return 0


def _has_table(conn, name) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _fmt(f) -> str:
    p = "-" if f["probability_up"] is None else f"{f['probability_up']:.2f}"
    rng = f" [{f['range_low']:.2f}–{f['range_high']:.2f}]" if f["range_low"] is not None else ""
    synth = " SYNTHETIC" if f["is_synthetic"] else ""
    state = f.get("decision_state", "LEGACY")
    return (f"{f['asset_id']:<28} h{f['horizon']}{f['horizon_unit'][:3]:<4} {f['predicted_direction']:<7}"
            f" p_up={p} ({f['probability_status']}) {state:<20}{rng}{synth}")


def cmd_forecast_list(ctx) -> int:
    rows = latest_forecasts(ctx.conn, ctx.args.asset, limit=ctx.args.limit)
    if ctx.args.state:
        rows = [r for r in rows if r.get("decision_state", "LEGACY") == ctx.args.state]
    data = [r.to_dict() for r in rows]
    ctx.emit(data, "\n".join(_fmt(d) for d in data) or "no forecasts yet — run `mi analyze`")
    return 0


def cmd_forecast_show(ctx) -> int:
    from .forecasts.store import get_forecast

    f = get_forecast(ctx.conn, ctx.args.forecast_id)
    if f is None:
        print(f"error: no forecast {ctx.args.forecast_id}", file=__import__("sys").stderr)
        return 9
    d = f.to_dict()
    state = d.get("decision_state", "LEGACY")
    reason = ("pre-eligibility forecast; rerun analysis before treating it as actionable"
              if state == "LEGACY" else d["state_reason"])
    text = [
        f"forecast {d['forecast_id']}  (immutable record; research/simulation only)",
        f"asset {d['asset_id']}  horizon {d['horizon']} {d['horizon_unit']}  model {d['model_id']}@{d['model_version']}",
        f"as of {d['as_of']}  reference {d['reference_session']} close {d['reference_price']}"
        f" via {d['reference_source']}" + ("  [SYNTHETIC]" if d["is_synthetic"] else ""),
        f"direction {d['predicted_direction']}  probability_up {d['probability_up']} ({d['probability_status']})",
        f"state {state}  because {reason}"
        + (f"  ({d['strong_sell_kind']})" if d["strong_sell_kind"] else ""),
        f"endpoint session {d['endpoint_session']}  deadline {d['evaluation_deadline']}  band ±{d['neutral_band']}",
        f"expected range {d['range_low']}–{d['range_high']} ({d['range_method'] or 'unavailable'})",
        "evidence:", *(f"  + {e}" for e in d["evidence_json"]), "counter-evidence:",
        *(f"  - {c}" for c in d["counter_evidence_json"]),
        f"regime {json.dumps(d['regime_json'])}", f"data quality {json.dumps(d['data_quality_json'])}",
        f"invalidation {json.dumps(d['invalidation_json'])}",
        f"revision {d['revision']}" + (f" of {d['supersedes_forecast_id']}: {d['revision_reason']}"
                                       if d["supersedes_forecast_id"] else ""),
    ]
    ctx.emit(d, "\n".join(text))
    return 0


def cmd_forecast_revise(ctx) -> int:
    if not ctx.args.reason:
        print("error: --reason is required; revisions never overwrite the original", file=__import__("sys").stderr)
        return 2
    new_id = revise(ctx.conn, ctx.args.forecast_id, {"state_reason": ctx.args.reason}, ctx.args.reason)
    ctx.emit({"forecast_id": new_id, "supersedes": ctx.args.forecast_id},
             f"created revision {new_id} (original {ctx.args.forecast_id} unchanged)")
    return 0


def cmd_runs(ctx) -> int:
    rows = ctx.conn.execute("SELECT * FROM analysis_runs ORDER BY created_at DESC LIMIT ?",
                            (ctx.args.limit,)).fetchall()
    ctx.emit([dict(r) for r in rows], "\n".join(
        f"{r['run_id']} {r['created_at']} {r['kind']:<8} as_of={r['as_of']} assets={r['assets']}"
        f" forecasts={r['forecasts']} models={r['model_id']}" for r in rows) or "no analysis runs")
    return 0


def register(sub) -> None:
    an = sub.add_parser("analyze", help="run the analytics pipeline and store forecasts")
    an.add_argument("--asset", action="append")
    an.add_argument("--kind", choices=["manual", "backtest"], default="manual")
    an.set_defaults(fn=cmd_analyze)

    fc = sub.add_parser("forecast", help="inspect stored forecasts").add_subparsers(dest="sub", required=True)
    ls = fc.add_parser("list")
    ls.add_argument("--asset")
    ls.add_argument("--state")
    ls.add_argument("--limit", type=int, default=200)
    ls.set_defaults(fn=cmd_forecast_list)
    sh = fc.add_parser("show")
    sh.add_argument("forecast_id")
    sh.set_defaults(fn=cmd_forecast_show)
    rv = fc.add_parser("revise", help="create a linked revision (original is kept)")
    rv.add_argument("forecast_id")
    rv.add_argument("--reason", required=True)
    rv.set_defaults(fn=cmd_forecast_revise)

    r = sub.add_parser("runs", help="analysis run history")
    r.add_argument("--limit", type=int, default=20)
    r.set_defaults(fn=cmd_runs)
