"""Historical, leakage-resistant evaluation of baselines and candidate models.

Flow per (asset_class, horizon): build samples from stored bars using as-of
features and exact-endpoint labels, each stamped with WHEN its features and its
label became known (UTC session closes); plan expanding walk-forward folds that
are purged by label time (see splits.py); for each fold fit on train only,
calibrate on validation only and score the fold's held-out test block; compare
against the strongest baseline ON THE SAME SAMPLES; record a run manifest with
the fold windows that actually ran, and store the last fold's model as a
candidate (never promoting it). Results are fixture results, not evidence of
real predictive skill.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime

from .. import __version__
from ..analysis.features import feature_table, snapshot
from ..analysis.instruments import instrument_type_for, periods_per_year
from ..calendars import calendar_for, calendar_version
from ..clock import utc_iso
from ..data.corporate_actions import adjusted_segments
from ..data.manifest import build_manifest
from ..data.store import preferred_provider
from ..errors import DatasetBlocked
from ..forecasts.conventions import direction_of, label
from ..registry import AssetKey
from .learned import PlattCalibrator, LogisticRegression, vector
from .metrics import Scored, compare, compare_best, score
from .registry import PROMOTION_CRITERIA, register_candidate
from .splits import Fold, assert_no_overlap, walk_forward

PURGE_RULE = "label known before next segment starts"
BASELINES = ("baseline_persistence", "baseline_class_frequency")


@dataclass
class Sample:
    key: tuple
    asset_id: str
    session_date: str
    x: list
    label: str  # up | down | neutral
    persistence: str  # up | down | neutral from the trailing h-period return
    as_of: datetime  # reference session close (UTC): when the features were known
    label_at: datetime  # endpoint session close (UTC): when the label became known


@dataclass
class EvalResult:
    run_id: str
    status: str
    samples: int = 0
    metrics: dict = field(default_factory=dict)
    comparisons: dict = field(default_factory=dict)
    registered: str | None = None
    note: str = ""

    def to_dict(self):
        return dict(self.__dict__)


def build_samples(conn, keys, horizon, band, provider_order=("fixture",), min_bars=60,
                  providers: dict | None = None) -> list[Sample]:
    """Samples from stored bars, one derived segment at a time.

    Unadjusted stock series are split-adjusted with the recorded corporate actions and cut
    into segments at actions whose price factor is unknown (see `adjusted_segments`);
    labels never cross a segment boundary, so such an action cannot leak across it."""
    out = []
    for key in keys:
        provider = (providers or {}).get(key.asset_id) or preferred_provider(conn, key.asset_id, provider_order)
        if provider is None:
            continue
        segs, _info = adjusted_segments(conn, key, provider)
        cal = calendar_for(key.asset_class, key.venue)
        for bars in segs:
            if len(bars) < min_bars + horizon:
                continue
            table = feature_table(
                bars, periods_per_year(key.asset_class, key.venue, instrument_type_for(conn, key)))
            by_date = {b.session_date: b for b in bars}
            for i in range(len(bars)):
                snap = snapshot(bars, table, i)
                if snap.critical_missing:
                    continue
                lab = label(by_date, cal, bars[i].session_date, horizon, band)
                if lab is None:
                    continue
                j = i - horizon
                trailing = direction_of(bars[i].close / bars[j].close - 1, band) if j >= 0 else "neutral"
                out.append(Sample((key.asset_id, bars[i].session_date.isoformat()), key.asset_id,
                                  bars[i].session_date.isoformat(), vector(snap.values), lab[0], trailing,
                                  cal.session_close_utc(bars[i].session_date),
                                  cal.session_close_utc(lab[2].session_date)))
    # Chronological by the instant the forecast could have been made. Venues close
    # at different instants, so a calendar date is not a usable sort key.
    out.sort(key=lambda s: (s.as_of, s.asset_id))
    return out


def plan_folds(samples: list[Sample], folds: int = 3, embargo: int = 0) -> list[Fold]:
    """Walk-forward folds purged by label time; every fold is leakage-checked."""
    return walk_forward([s.as_of for s in samples], [s.label_at for s in samples],
                        folds=folds, embargo=embargo)


def fold_windows(samples: list[Sample], plan: list[Fold]) -> list[dict]:
    def window(idx, purged=None):
        w = {"samples": len(idx),
             "from": utc_iso(min(samples[i].as_of for i in idx)) if idx else None,
             "to": utc_iso(max(samples[i].as_of for i in idx)) if idx else None}
        if purged is not None:
            w["purged"] = purged
        return w

    return [{"fold": f.index + 1, "train": window(f.train, f.purged.get("train", 0)),
             "validation": window(f.validation, f.purged.get("validation", 0)), "test": window(f.test)}
            for f in plan]


def data_version(conn, keys, now: datetime, provider_order=("fixture",), providers: dict | None = None) -> str:
    """The dataset digest of the series an evaluation would use (see data.manifest)."""
    chosen = {k.asset_id: (providers or {}).get(k.asset_id) or preferred_provider(conn, k.asset_id, provider_order)
              for k in keys}
    m = build_manifest(conn, now, [k.asset_id for k in keys],
                       series=[(a, p) for a, p in chosen.items() if p])
    return m["digest"]


def _any_synthetic(conn, series: list[dict]) -> bool:
    return any(
        s["data_status"] == "synthetic" or conn.execute(
            "SELECT 1 FROM observations WHERE asset_id=? AND provider=? AND is_synthetic=1 LIMIT 1",
            (s["asset_id"], s["provider"])).fetchone() is not None
        for s in series)


def _run_note(conn, manifest: dict, validated: bool) -> str:
    series = manifest["series"]
    synthetic = _any_synthetic(conn, series)
    if synthetic:
        note = "fixture/synthetic data; results are not evidence of real predictive skill"
    elif validated:
        note = "validated dataset: historical replay of eligible series; not evidence of future performance"
    else:
        note = "exploratory: dataset not eligible for validated evaluation; results are not evidence of predictive skill"
    if not synthetic and not all(s["point_in_time"]["suitable"] for s in series):
        note += " Not point-in-time: availability is assumed at each bar's close."
    return note


def run_evaluation(conn, asset_class: str, horizon: int, now: datetime, band: float = 0.0,
                   provider_order=("fixture",), folds: int = 3, embargo: int = 0,
                   max_assets: int = 50, validated: bool = False) -> EvalResult:
    keys = [AssetKey.from_id(r[0]) for r in conn.execute(
        "SELECT asset_id FROM assets WHERE status='active' AND asset_class=? ORDER BY asset_id LIMIT ?",
        (asset_class, max_assets))]
    chosen = {k.asset_id: preferred_provider(conn, k.asset_id, provider_order) for k in keys}
    m = build_manifest(conn, now, [k.asset_id for k in keys],
                       series=[(a, p) for a, p in chosen.items() if p])
    excluded = []
    if validated:
        eligible = []
        for s in m["series"]:
            if s["eligibility"]["validated_evaluation"]:
                eligible.append(s)
            else:
                excluded.append({"asset_id": s["asset_id"], "provider": s["provider"],
                                 "blockers": s["eligibility"]["blockers"]})
        if not eligible:
            details = "; ".join(f"{e['asset_id']} ({e['provider']}): {', '.join(e['blockers'])}"
                                for e in excluded) or "no stored observations for this asset class"
            raise DatasetBlocked("BLOCKED: no series is eligible for validated evaluation: " + details)
        keep = {s["asset_id"] for s in eligible}
        keys = [k for k in keys if k.asset_id in keep]
        m = build_manifest(conn, now, [k.asset_id for k in keys],
                           series=[(a, p) for a, p in chosen.items() if p and a in keep])
    samples = build_samples(conn, keys, horizon, band, provider_order, providers=chosen)
    # Every setting that changes the results is part of the run's identity.
    run_id = "ev_" + hashlib.sha256(f"{asset_class}|{horizon}|{utc_iso(now)}|{len(samples)}|{band}|{folds}|{embargo}"
                                    f"|{calendar_version()}|{m['digest']}|{int(validated)}"
                                    .encode()).hexdigest()[:16]
    criteria = dict(PROMOTION_CRITERIA)
    plan, plan_error = [], None
    try:
        if len(samples) < 100:
            raise ValueError(f"only {len(samples)} samples; need at least 100")
        plan = plan_folds(samples, folds, embargo)
    except ValueError as exc:
        plan_error = str(exc)
    dataset = {
        "digest": m["digest"], "validated": bool(validated),
        "eligible": bool(m["series"]) and all(s["eligibility"]["validated_evaluation"] for s in m["series"]),
        "excluded": excluded,
        "point_in_time": bool(m["series"]) and all(s["point_in_time"]["suitable"] for s in m["series"]),
        "series": [{"asset_id": s["asset_id"], "provider": s["provider"], "data_status": s["data_status"],
                    "adjustment": s["adjustment"], "content_digest": s["content_digest"],
                    "blockers": s["eligibility"]["blockers"]} for s in m["series"]],
    }
    manifest = {
        "code_version": __version__, "asset_class": asset_class, "horizon": horizon, "band": band,
        "assets": [k.asset_id for k in keys], "samples": len(samples),
        "data_version": m["digest"], "dataset": dataset, "seed": 0, "folds": folds,
        "fold_windows": fold_windows(samples, plan), "purge": PURGE_RULE, "embargo": embargo,
        "created_at": utc_iso(now), "note": _run_note(conn, m, validated),
    }
    conn.execute(
        "INSERT INTO evaluation_runs (run_id, created_at, kind, manifest_json, criteria_json, model_id,"
        " model_version, horizon, asset_class, samples, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, utc_iso(now), "historical", json.dumps(manifest, sort_keys=True), json.dumps(criteria),
         f"logistic_{asset_class}", "pending", horizon, asset_class, len(samples), "running"))
    res = EvalResult(run_id, "running", len(samples), note=manifest["note"])
    try:
        if plan_error:
            raise ValueError(plan_error)
        _evaluate(conn, run_id, samples, plan, horizon, res)
        # One write: after this the run is frozen (migration 0009 trigger), and promotion
        # reloads these stored metrics instead of trusting any caller.
        conn.execute("UPDATE evaluation_runs SET status='ok', model_version=?, metrics_json=?, comparisons_json=?"
                     " WHERE run_id=?", (res.registered or "-", json.dumps(res.metrics), json.dumps(res.comparisons),
                                         run_id))
        res.status = "ok"
    except ValueError as exc:
        conn.execute("UPDATE evaluation_runs SET status='failed' WHERE run_id=?", (run_id,))
        res.status, res.note = "failed", str(exc)
    return res


def _labelled(rows):
    return [s for s in rows if s.label in ("up", "down")]


def _fit_fold(k, train, val):
    tr = _labelled(train)
    if len(tr) < 50 or len({s.label for s in tr}) < 2:
        raise ValueError(f"fold {k}: training segment lacks usable labels")
    lr = LogisticRegression.fit([s.x for s in tr], [1 if s.label == "up" else 0 for s in tr])
    val_ok = _labelled(val)
    calibrator = PlattCalibrator.fit([lr.logit(s.x) for s in val_ok],
                                     [1 if s.label == "up" else 0 for s in val_ok]) if val_ok else None
    freq_dir = "up" if sum(1 for s in tr if s.label == "up") / len(tr) > 0.5 else "down"
    variants = {
        "baseline_persistence": lambda s: (s.persistence, None),
        "baseline_class_frequency": lambda s: (freq_dir, None),
        "logistic_raw": lambda s: (_dir(lr.probability(s.x)), lr.probability(s.x)),
        "logistic_calibrated": lambda s: (
            (_dir(calibrator.calibrate(lr.logit(s.x))), calibrator.calibrate(lr.logit(s.x)))
            if calibrator else ("neutral", None)),
    }
    return lr, calibrator, len(tr), variants


def _predict(fn, rows):
    out = []
    for s in rows:
        direction, probability = fn(s)
        out.append(Scored(direction, s.label, probability, asset_id=s.asset_id))
    return out


def _matched(candidate, baseline):
    """Accuracy comparison on the samples where BOTH made a scorable prediction."""
    def ok(p):
        return p.predicted in ("up", "down") and p.realized in ("up", "down")

    common = [i for i in range(len(candidate)) if ok(candidate[i]) and ok(baseline[i])]
    cmp = compare(score([baseline[i] for i in common]), score([candidate[i] for i in common]))
    cmp["matched_samples"] = len(common)
    return cmp


def _evaluate(conn, run_id, samples, plan, horizon, res):
    """Fit, calibrate and score every fold. The registered candidate is the LAST
    fold's model, so the promotion metrics describe that model on its own
    held-out test block; earlier folds and the pooled out-of-sample test set are
    reported alongside so one lucky block cannot pass unnoticed."""
    as_of = [s.as_of for s in samples]
    label_at = [s.label_at for s in samples]
    pooled = {}  # variant -> out-of-sample test predictions across all folds
    per_fold = []
    for f in plan:
        assert_no_overlap(f, as_of, label_at)  # defence in depth; walk_forward checks too
        k = f.index + 1
        segments = {"train": [samples[i] for i in f.train], "validation": [samples[i] for i in f.validation],
                    "test": [samples[i] for i in f.test]}
        lr, calibrator, train_rows, variants = _fit_fold(k, segments["train"], segments["validation"])
        preds = {}
        for name, fn in variants.items():
            for seg, rows in segments.items():
                p = _predict(fn, rows)
                rep = score(p)
                preds[(name, seg)] = (p, rep)
                _store(conn, run_id, f"f{k}:{seg}", name, rep)
            pooled.setdefault(name, []).extend(preds[(name, "test")][0])
        per_fold.append({"fold": k, "segments": segments, "preds": preds, "lr": lr,
                         "calibrator": calibrator, "train_rows": train_rows})
    oos = {}
    for name, p in pooled.items():
        oos[name] = score(p)
        _store(conn, run_id, "oos:test", name, oos[name])

    last = per_fold[-1]
    cand = last["preds"][("logistic_calibrated", "test")]
    test_rep = cand[1]
    best = compare_best(cand[0], {b: last["preds"][(b, "test")][0] for b in BASELINES})
    res.comparisons = {
        "persistence_vs_logistic_calibrated": _matched(cand[0], last["preds"][("baseline_persistence", "test")][0]),
        "class_frequency_vs_logistic_calibrated": _matched(
            cand[0], last["preds"][("baseline_class_frequency", "test")][0]),
        "best_baseline": best,
        "oos_best_baseline": compare_best(pooled["logistic_calibrated"], {b: pooled[b] for b in BASELINES}),
    }
    res.metrics = {
        "folds": len(plan),
        "train_samples": len(last["segments"]["train"]),
        "validation_samples": len(last["segments"]["validation"]),
        "test_samples": len(last["segments"]["test"]),
        "segment_test": test_rep.to_dict(),
        "calibration_error": test_rep.calibration_error,  # held-out test, never the calibration set
        "calibrated": last["calibrator"] is not None,
        "coverage": test_rep.coverage,
        "improvement": best["delta"],
        "walk_forward": {
            "pooled_test": oos["logistic_calibrated"].to_dict(),
            "per_fold": [{"fold": pf["fold"], "test_samples": len(pf["segments"]["test"]),
                          "accuracy": pf["preds"][("logistic_calibrated", "test")][1].accuracy,
                          "calibration_error": pf["preds"][("logistic_calibrated", "test")][1].calibration_error}
                         for pf in per_fold],
        },
    }

    version = hashlib.sha256(f"{run_id}|model".encode()).hexdigest()[:10]
    spec = {
        "horizon": horizon, "asset_class": _class_of(conn, run_id), "train_rows": last["train_rows"],
        "calibrated_on": "validation", "fold": last["fold"], "model": last["lr"].to_spec(),
        "calibrator": last["calibrator"].to_spec() if last["calibrator"] else None, "evaluation_run": run_id,
    }
    register_candidate(conn, f"logistic_{spec['asset_class']}", version, spec,
                       cues={"metrics": res.metrics, "comparisons": res.comparisons})
    res.registered = version


def _dir(p: float) -> str:
    return "up" if p > 0.5 else "down" if p < 0.5 else "neutral"


def _store(conn, run_id, segment, variant, rep):
    conn.execute(
        "INSERT INTO evaluation_results (run_id, segment, asset_class, horizon, model_id, model_version,"
        " variant, metrics_json, confusion_json, reliability_json, sparse) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, segment, _class_of(conn, run_id), _horizon_of(conn, run_id),
         f"logistic_{_class_of(conn, run_id)}", "-", variant, json.dumps(rep.to_dict()),
         json.dumps(rep.confusion), json.dumps(rep.reliability), int(rep.sparse)))


def _class_of(conn, run_id):
    return conn.execute("SELECT asset_class FROM evaluation_runs WHERE run_id=?", (run_id,)).fetchone()[0]


def _horizon_of(conn, run_id):
    return conn.execute("SELECT horizon FROM evaluation_runs WHERE run_id=?", (run_id,)).fetchone()[0]


def recent_runs(conn, limit: int = 20) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT run_id, created_at, asset_class, horizon, samples, status FROM evaluation_runs"
        " ORDER BY created_at DESC LIMIT ?", (limit,))]


def drift_report(conn, model_id: str | None = None, window: int = 60) -> dict:
    """Compare calibration/accuracy on the most recent resolved outcomes with the
    preceding period. A flag is informational; it never auto-changes models."""
    sql = ("SELECT o.forecast_id, o.realized_direction, o.realized_return, f.predicted_direction,"
           " f.probability_up, o.evaluated_at FROM forecast_outcomes o JOIN forecasts f"
           " ON f.forecast_id=o.forecast_id WHERE o.status='resolved'")
    params = []
    if model_id:
        sql += " AND f.model_id=?"
        params.append(model_id)
    sql += " ORDER BY o.evaluated_at, o.forecast_id"
    rows = conn.execute(sql, params).fetchall()
    if len(rows) < window * 2:
        return {"status": "insufficient data", "resolved": len(rows), "window": window}
    early, late = rows[-2 * window:-window], rows[-window:]

    def accuracy(chunk):
        scored = [r for r in chunk if r["predicted_direction"] in ("up", "down")
                  and r["realized_direction"] in ("up", "down")]
        return (sum(r["predicted_direction"] == r["realized_direction"] for r in scored) / len(scored)
                if scored else None)

    a, b = accuracy(early), accuracy(late)
    delta = None if a is None or b is None else round(b - a, 4)
    return {"status": "drift" if delta is not None and delta < -0.10 else "stable",
            "early_accuracy": a, "late_accuracy": b, "delta": delta, "window": window,
            "resolved": len(rows), "note": "informational only; no automatic model change"}
