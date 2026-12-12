"""`mi evaluate`, `mi outcomes`, `mi models`, `mi accuracy` commands."""

from __future__ import annotations

import json
import sys

from .evaluation.harness import drift_report, run_evaluation
from .evaluation.metrics import Scored, score
from .evaluation.outcomes import resolve_due, summarise
from .evaluation.registry import PROMOTION_CRITERIA, _criteria_failures, promote, rollback


def cmd_evaluate(ctx) -> int:
    a = ctx.args
    res = run_evaluation(ctx.conn, a.asset_class, a.horizon, ctx.clock.now(),
                         band=ctx.config.analysis.neutral_return_band,
                         provider_order=ctx.config.providers.enabled, folds=a.folds, embargo=a.embargo)
    if res.status != "ok":
        print(f"evaluation failed: {res.note}", file=sys.stderr)
        return 2
    m = res.metrics
    t = m["segment_test"]
    best = res.comparisons["best_baseline"]
    oos = m["walk_forward"]["pooled_test"]
    folds = "; ".join(f"f{f['fold']} acc={f['accuracy']} n={f['test_samples']}" for f in m["walk_forward"]["per_fold"])
    text = (
        f"run {res.run_id} ({a.asset_class}, horizon {a.horizon}): {res.samples} samples, "
        f"{m['folds']} walk-forward folds purged by label time (embargo {a.embargo})\n"
        f"  registered model = last fold [train {m['train_samples']} / val {m['validation_samples']} / "
        f"test {m['test_samples']}]\n"
        f"  its held-out test: accuracy {t['accuracy']} (95% CI {t['accuracy_ci']}) on {t['evaluated']} scored, "
        f"coverage {t['coverage']}, Brier {t['brier']}, calibration error {m['calibration_error']}\n"
        f"  vs best baseline ({best['best_baseline']}) on {best['matched_samples']} matched samples: "
        f"baseline {best['baseline_accuracy']}, candidate {best['candidate_accuracy']}, delta {best['delta']}\n"
        f"  all folds' test blocks: accuracy {oos['accuracy']} on {oos['evaluated']} scored ({folds})"
        + ("\n  SPARSE — not interpretable" if t["sparse"] else "")
        + f"\n  candidate registered as logistic_{a.asset_class}@{res.registered} (status: candidate; "
          "promotion requires `mi models promote --approve`)"
        + "\n  fixture/synthetic data: this is not evidence of real predictive skill")
    ctx.emit(res.to_dict(), text)
    return 0


def cmd_results(ctx) -> int:
    rows = ctx.conn.execute(
        "SELECT r.run_id, r.segment, r.asset_class, r.horizon, r.variant, r.metrics_json, r.sparse,"
        " e.created_at FROM evaluation_results r JOIN evaluation_runs e ON e.run_id=r.run_id"
        + (" WHERE r.run_id=?" if ctx.args.run else "")
        + " ORDER BY e.created_at DESC, r.id LIMIT ?",
        ([ctx.args.run] if ctx.args.run else []) + [ctx.args.limit]).fetchall()
    out = []
    for r in rows:
        m = json.loads(r["metrics_json"])
        out.append({"run": r["run_id"], "segment": r["segment"], "variant": r["variant"],
                    "accuracy": m["accuracy"], "brier": m["brier"], "samples": m["evaluated"],
                    "sparse": bool(r["sparse"])})
    lines = [f"{o['run']:<20} {o['segment']:<14} {o['variant']:<26} acc={o['accuracy']} "
             f"brier={o['brier']} n={o['samples']}" + (" SPARSE" if o["sparse"] else "") for o in out]
    ctx.emit(out, "\n".join(lines) or "no evaluation results")
    return 0


def cmd_outcomes(ctx) -> int:
    rep = resolve_due(ctx.conn, ctx.clock.now())
    s = summarise(ctx.conn)
    ctx.emit({"resolved_this_run": rep.to_dict(), "totals": s.to_dict()},
             f"resolved {rep.resolved}, missing {rep.missing}, invalidated {rep.invalidated}, "
             f"abstained {rep.abstained}, still pending {rep.pending}\n"
             f"by status {s.by_status}\nby direction {s.by_direction}")
    return 0


def cmd_models(ctx) -> int:
    rows = ctx.conn.execute("SELECT * FROM model_registry ORDER BY created_at DESC, model_id").fetchall()
    out = [{"model_id": r["model_id"], "version": r["version"], "status": r["status"], "kind": r["kind"],
            "created_at": r["created_at"], "notes": r["notes"]} for r in rows]
    ctx.emit(out, "\n".join(f"{o['model_id']}@{o['version']:<12} {o['status']:<10} {o['kind']:<9} {o['created_at']}"
                            for o in out) or "no models registered")
    return 0


def cmd_promote(ctx) -> int:
    a = ctx.args
    row = ctx.conn.execute("SELECT * FROM model_registry WHERE model_id=? AND version=?",
                           (a.model_id, a.version)).fetchone()
    if row is None:
        print("error: model not found", file=sys.stderr)
        return 9
    cues = json.loads(row["notes"] or "{}")
    run_id = json.loads(row["spec_json"] or "{}").get("evaluation_run")
    if not a.approve:
        fails = _criteria_failures(cues.get("metrics", {}), PROMOTION_CRITERIA)
        print("Would promote " + a.model_id + "@" + a.version + " (recorded predeclared criteria).\n"
              + ("Blocking: " + "; ".join(fails) if fails else "Criteria appear satisfied.")
              + "\nRe-run with --approve to promote.", file=sys.stderr)
        return 3
    try:
        res = promote(ctx.conn, a.model_id, a.version, a.approved_by, cues.get("metrics", {}), run_id)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 5
    ctx.emit(res, f"promoted {a.model_id}@{a.version} by {a.approved_by}; previous models retired")
    return 0


def cmd_rollback(ctx) -> int:
    res = rollback(ctx.conn, ctx.args.model_id, ctx.args.to_version, ctx.args.reason)
    ctx.emit(res, f"rolled back: active {res['model_id']}@{res['active_version']}")
    return 0


def cmd_accuracy(ctx) -> int:
    rows = ctx.conn.execute(
        "SELECT f.asset_class, f.horizon, f.model_id, f.predicted_direction, o.realized_direction,"
        " f.probability_up FROM forecasts f JOIN forecast_outcomes o ON o.forecast_id=f.forecast_id"
        " WHERE o.status='resolved'").fetchall()
    groups = {}
    for r in rows:
        key = (r["asset_class"], r["horizon"], r["model_id"])
        groups.setdefault(key, []).append(Scored(r["predicted_direction"], r["realized_direction"],
                                                 r["probability_up"]))
    out = []
    for (cls, h, model), preds in sorted(groups.items()):
        rep = score(preds)
        out.append({"asset_class": cls, "horizon": h, "model": model, **rep.to_dict()})
    lines = [f"{o['asset_class']:<7} h{o['horizon']} {o['model']:<22} acc={o['accuracy']} "
             f"ci={o['accuracy_ci']} n={o['evaluated']} coverage={o['coverage']} brier={o['brier']}"
             + (" SPARSE" if o["sparse"] else "") for o in out]
    ctx.emit(out, "\n".join(lines) or "no resolved outcomes yet")
    return 0


def cmd_drift(ctx) -> int:
    r = drift_report(ctx.conn, ctx.args.model_id)
    ctx.emit(r, json.dumps(r, indent=2) if ctx.args.json else
             f"{r['status']}: early {r.get('early_accuracy')} → late {r.get('late_accuracy')} "
             f"(delta {r.get('delta')}, {r.get('resolved')} resolved)")
    return 0


def register(sub) -> None:
    ev = sub.add_parser("evaluate", help="historical walk-forward evaluation").add_subparsers(dest="sub", required=True)
    run = ev.add_parser("run")
    run.add_argument("--class", dest="asset_class", choices=["stock", "crypto"], required=True)
    run.add_argument("--horizon", type=int, choices=[1, 2, 3, 4, 5], required=True)
    run.add_argument("--folds", type=int, default=3, help="expanding walk-forward folds (default 3)")
    run.add_argument("--embargo", type=int, default=0,
                     help="extra distinct timestamps between a label becoming known and the next segment")
    run.set_defaults(fn=cmd_evaluate)
    res = ev.add_parser("results")
    res.add_argument("--run")
    res.add_argument("--limit", type=int, default=40)
    res.set_defaults(fn=cmd_results)

    oc = sub.add_parser("outcomes", help="resolve due forecasts and summarise")
    oc.set_defaults(fn=cmd_outcomes)

    mods = sub.add_parser("models", help="registry, promotion, rollback").add_subparsers(dest="sub", required=True)
    mods.add_parser("list").set_defaults(fn=cmd_models)
    pr = mods.add_parser("promote")
    pr.add_argument("model_id")
    pr.add_argument("version")
    pr.add_argument("--approve", action="store_true")
    pr.add_argument("--approved-by", default="user", help="who approves (recorded)")
    pr.set_defaults(fn=cmd_promote)
    rb = mods.add_parser("rollback")
    rb.add_argument("model_id")
    rb.add_argument("to_version")
    rb.add_argument("--reason", required=True)
    rb.set_defaults(fn=cmd_rollback)

    acc = sub.add_parser("accuracy", help="resolved-outcome accuracy by class/horizon/model")
    acc.set_defaults(fn=cmd_accuracy)
    dr = sub.add_parser("drift", help="calibration/accuracy drift check")
    dr.add_argument("--model-id")
    dr.set_defaults(fn=cmd_drift)
