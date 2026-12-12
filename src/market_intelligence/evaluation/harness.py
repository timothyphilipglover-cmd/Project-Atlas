"""Historical, leakage-resistant evaluation of baselines and candidate models.

Flow per (asset_class, horizon): build samples from stored bars using as-of
features and exact-endpoint labels; sort chronologically; split with purging;
fit on train only; calibrate on validation only; report validation and test;
compare against baselines ON THE SAME SAMPLES; record a run manifest and store
the candidate (never promoting it). Results are fixture results, not evidence of
real predictive skill.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .. import __version__
from ..analysis.features import feature_table, snapshot
from ..calendars import calendar_for
from ..clock import utc_iso
from ..data.store import load_series, preferred_provider
from ..db.connection import write_transaction
from ..forecasts.conventions import direction_of, label
from ..registry import AssetKey
from .learned import PlattCalibrator, LogisticRegression, vector
from .metrics import Scored, compare, score
from .registry import PROMOTION_CRITERIA, register_candidate
from .splits import assert_no_overlap, purged_split


@dataclass
class Sample:
    key: tuple
    asset_id: str
    session_date: str
    x: list
    label: str  # up | down | neutral
    persistence: str  # up | down | neutral from the trailing h-period return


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


def build_samples(conn, keys, horizon, band, provider_order=("fixture",), min_bars=60) -> list[Sample]:
    out = []
    for key in keys:
        provider = preferred_provider(conn, key.asset_id, provider_order)
        if provider is None:
            continue
        bars = load_series(conn, key.asset_id, provider)
        if len(bars) < min_bars + horizon:
            continue
        cal = calendar_for(key.asset_class, key.venue)
        table = feature_table(bars, 252 if key.asset_class == "stock" else 365)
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
                              bars[i].session_date.isoformat(), vector(snap.values), lab[0], trailing))
    out.sort(key=lambda s: (s.session_date, s.asset_id))
    return out


def data_version(conn, keys) -> str:
    rows = conn.execute("SELECT asset_id, count(*), max(session_date) FROM observations GROUP BY asset_id").fetchall()
    return hashlib.sha256(json.dumps([tuple(r) for r in rows], sort_keys=True).encode()).hexdigest()[:16]


def run_evaluation(conn, asset_class: str, horizon: int, now: datetime, band: float = 0.0,
                   provider_order=("fixture",), folds: int = 1, max_assets: int = 50) -> EvalResult:
    keys = [AssetKey.from_id(r[0]) for r in conn.execute(
        "SELECT asset_id FROM assets WHERE status='active' AND asset_class=? ORDER BY asset_id LIMIT ?",
        (asset_class, max_assets))]
    samples = build_samples(conn, keys, horizon, band, provider_order)
    run_id = "ev_" + hashlib.sha256(f"{asset_class}|{horizon}|{utc_iso(now)}|{len(samples)}".encode()).hexdigest()[:16]
    criteria = dict(PROMOTION_CRITERIA)
    manifest = {
        "code_version": __version__, "asset_class": asset_class, "horizon": horizon, "band": band,
        "assets": [k.asset_id for k in keys], "samples": len(samples),
        "data_version": data_version(conn, keys), "seed": 0, "folds": folds,
        "purge": horizon + 1, "created_at": utc_iso(now),
        "note": "fixture/synthetic data; results are not evidence of real predictive skill",
    }
    conn.execute(
        "INSERT INTO evaluation_runs (run_id, created_at, kind, manifest_json, criteria_json, model_id,"
        " model_version, horizon, asset_class, samples, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, utc_iso(now), "historical", json.dumps(manifest, sort_keys=True), json.dumps(criteria),
         f"logistic_{asset_class}", "pending", horizon, asset_class, len(samples), "running"))
    res = EvalResult(run_id, "running", len(samples))
    try:
        _evaluate(conn, run_id, samples, horizon, band, run_id, res, now)
        conn.execute("UPDATE evaluation_runs SET status='ok', model_version=? WHERE run_id=?", (res.registered or "-", run_id))
        res.status = "ok"
    except ValueError as exc:
        conn.execute("UPDATE evaluation_runs SET status='failed' WHERE run_id=?", (run_id,))
        res.status, res.note = "failed", str(exc)
    return res


def _evaluate(conn, run_id, samples, horizon, band, tag, res, now):
    if len(samples) < 100:
        raise ValueError(f"only {len(samples)} samples; need at least 100")
    fold = purged_split(len(samples), purge=horizon + 1)
    assert_no_overlap(fold, horizon + 1)
    train = [samples[i] for i in fold.train]
    val = [samples[i] for i in fold.validation]
    test = [samples[i] for i in fold.test]
    tr = [s for s in train if s.label in ("up", "down")]
    if len(tr) < 50 or len({s.label for s in tr}) < 2:
        raise ValueError("training segment lacks usable labels")
    lr = LogisticRegression.fit([s.x for s in tr], [1 if s.label == "up" else 0 for s in tr])
    val_ok = [s for s in val if s.label in ("up", "down")]
    calibrator = PlattCalibrator.fit([lr.logit(s.x) for s in val_ok],
                                     [1 if s.label == "up" else 0 for s in val_ok]) if val_ok else None
    up_freq = sum(1 for s in tr if s.label == "up") / len(tr)
    freq_dir = "up" if up_freq > 0.5 else "down"

    variants = {
        "baseline_persistence": lambda s: (s.persistence, None),
        "baseline_class_frequency": lambda s: (freq_dir, None),
        "logistic_raw": lambda s: (_dir(lr.probability(s.x)), lr.probability(s.x)),
        "logistic_calibrated": lambda s: (
            (_dir(calibrator.calibrate(lr.logit(s.x))), calibrator.calibrate(lr.logit(s.x)))
            if calibrator else ("neutral", None)),
    }
    segments = {"train": train, "validation": val, "test": test}
    scored = {}
    for name, fn in variants.items():
        for seg, rows in segments.items():
            preds = []
            for s in rows:
                direction, probability = fn(s)
                preds.append(Scored(direction, s.label, probability, asset_id=s.asset_id))
            rep = score(preds)
            scored[(name, seg)] = (rows, preds, rep)
            _store(conn, run_id, seg, name, rep)

    test_rep = scored[("logistic_calibrated", "test")][2]
    res.metrics = {
        "train_samples": len(train), "validation_samples": len(val), "test_samples": len(test),
        "segment_test": test_rep.to_dict(),
        "calibration_error": scored[("logistic_calibrated", "validation")][2].calibration_error,
        "coverage": test_rep.coverage,
    }

    # Matched-sample comparison: identical samples where both candidate and the
    # persistence baseline made a scorable prediction.
    test_rows, test_preds, _ = scored[("logistic_calibrated", "test")]
    base_preds = scored[("baseline_persistence", "test")][1]

    def scorable(sample, pred):
        return pred.predicted in ("up", "down") and pred.realized in ("up", "down")

    cand = {s.key: p for s, p in zip(test_rows, test_preds) if scorable(s, p)}
    base = {s.key: p for s, p in zip(test_rows, base_preds) if scorable(s, p)}
    common = sorted(set(cand) & set(base))
    cand_rep, base_rep = score([cand[k] for k in common]), score([base[k] for k in common])
    cmp = compare(base_rep, cand_rep)
    cmp["matched_samples"] = len(common)
    res.comparisons = {"persistence_vs_logistic_calibrated": cmp}
    res.metrics["improvement"] = cmp["delta"]

    version = hashlib.sha256(f"{run_id}|model".encode()).hexdigest()[:10]
    spec = {
        "horizon": horizon, "asset_class": _class_of(conn, run_id), "train_rows": len(tr),
        "calibrated_on": "validation", "model": lr.to_spec(),
        "calibrator": calibrator.to_spec() if calibrator else None, "evaluation_run": run_id,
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
