"""Model registry: active/shadow candidates, manual promotion, rollback.

Promotion criteria are declared here once and recorded on every evaluation run
BEFORE results are computed. Nothing self-promotes; `promote` requires an
explicit approver string from the CLI (--approve).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from ..clock import utc_iso
from ..db.connection import write_transaction
from ..forecasts.decision import Gate
from ..forecasts.models import PersistenceBaseline, Prediction

PROMOTION_CRITERIA = {
    "min_train_samples": 300,
    "min_test_samples": 200,
    "min_improvement_over_best_baseline_accuracy": 0.02,
    "max_calibration_error": 0.05,
    "min_coverage": 0.90,
    "require_calibrated_probabilities": True,
    "manual_approval": True,
    "note": "declared before evaluation; no automatic promotion on recent success",
}


@dataclass(frozen=True)
class RidgeGate:
    min_probability: float = 0.55


class RegistryModel:
    """Adapter so a stored logistic model plugs into forecast models."""

    model_id = "logistic_v1"

    def __init__(self, spec: dict):
        from .learned import LogisticRegression, PlattCalibrator

        self.spec = spec
        self.lr = LogisticRegression.from_spec(spec["model"])
        self.calibrator = PlattCalibrator.from_spec(spec.get("calibrator"))
        self.version = spec.get("version", "1")
        self.description = "L2 logistic regression, Platt-calibrated on validation data"

    def predict(self, ctx, n: int) -> Prediction:
        snap = ctx.extras.get("snapshot")
        if snap is None or snap.critical_missing:
            return Prediction("abstain", note="critical features missing")
        # A model is trained for one asset class and one horizon; never reuse it
        # outside its declared scope.
        if self.spec.get("asset_class") not in (None, ctx.asset_class):
            return Prediction("abstain", note="model not trained for this asset class")
        if self.spec.get("horizon") not in (None, n):
            return Prediction("abstain", note="model not trained for this horizon")
        from .learned import vector

        logit = self.lr.logit(vector(snap.values))
        p = self.calibrator.calibrate(logit) if self.calibrator else self.lr.probability(vector(snap.values))
        d = "up" if p > 0.5 else "down" if p < 0.5 else "neutral"
        status = "calibrated" if self.calibrator else "not_calibrated"
        return Prediction(d, probability_up=p if status == "calibrated" else None,
                          probability_status=status, raw_score=logit,
                          note="logistic regression on grouped technical features")


def register_candidate(conn, model_id: str, version: str, spec: dict, cues: dict | None = None,
                       now: datetime | None = None) -> None:
    conn.execute(
        "INSERT INTO model_registry (model_id, version, kind, spec_json, status, gate_json, created_at, notes)"
        " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (model_id, version) DO NOTHING",
        (model_id, version, "logistic", json.dumps(spec), "candidate", None,
         utc_iso(now or datetime.now(timezone.utc)), json.dumps(cues or {})))


def active_models(conn, include_shadow: bool = True) -> list[tuple[RegistryModel, Gate, str]]:
    out = []
    rows = conn.execute("SELECT * FROM model_registry WHERE status='active'").fetchall()
    for r in rows:
        spec = json.loads(r["spec_json"])
        spec["version"] = r["version"]
        gate = Gate(True, 0.55, 2, "validated gate from promotion") if r["gate_json"] else Gate.closed()
        out.append((RegistryModel(spec), gate, "active"))
    if include_shadow:
        for r in conn.execute("SELECT * FROM model_registry WHERE status='candidate' ORDER BY created_at DESC LIMIT 2"):
            spec = json.loads(r["spec_json"])
            spec["version"] = r["version"]
            out.append((RegistryModel(spec), Gate.closed(), "shadow"))
    return out


def resolve_models(conn, asset_class: str):
    """Engine resolver: learned models first, plus the transparent baselines as shadows."""
    from ..forecasts.models import BASELINES

    models = active_models(conn, include_shadow=False)
    if not models:
        models = [(BASELINES["baseline_persistence"], Gate.closed(), "active")]
    shadow = [m for m in active_models(conn, include_shadow=True) if m[2] == "shadow"]
    return models + shadow


def promote(conn, model_id: str, version: str, approved_by: str, metrics: dict, run_id: str,
            criteria: dict = PROMOTION_CRITERIA, gate: dict | None = None) -> dict:
    if not approved_by or approved_by in ("auto", "system"):
        raise ValueError("promotion requires an explicit human approver")
    row = conn.execute("SELECT * FROM model_registry WHERE model_id=? AND version=?", (model_id, version)).fetchone()
    if row is None:
        raise LookupError(f"{model_id}@{version} not registered")
    if row["status"] not in ("candidate", "active"):
        raise ValueError(f"{model_id}@{version} is {row['status']}")
    fails = _criteria_failures(metrics, criteria)
    if fails:
        raise ValueError("criteria not met: " + "; ".join(fails))
    if conn.execute("SELECT 1 FROM evaluation_runs WHERE run_id=?", (run_id,)).fetchone() is None:
        raise ValueError(f"unknown evaluation run {run_id!r}; promotion must cite the run that produced the metrics")
    now = utc_iso(datetime.now(timezone.utc))
    prev = conn.execute("SELECT model_id, version FROM model_registry WHERE status='active'").fetchall()
    with write_transaction(conn):
        for p in prev:
            if (p["model_id"], p["version"]) != (model_id, version):
                conn.execute("UPDATE model_registry SET status='retired' WHERE model_id=? AND version=?",
                             (p["model_id"], p["version"]))
        conn.execute("UPDATE model_registry SET status='active', gate_json=? WHERE model_id=? AND version=?",
                     (json.dumps(gate or {"type": "ridge", "min_probability": 0.55, "min_supporting_groups": 2}),
                      model_id, version))
        conn.execute(
            "INSERT INTO model_promotions (model_id, version, previous_model_id, previous_version,"
            " approved_by, approved_at, criteria_json, metrics_json, evaluation_run_id)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (model_id, version, prev[0]["model_id"] if prev else None, prev[0]["version"] if prev else None,
             approved_by, now, json.dumps(criteria), json.dumps(metrics), run_id))
        conn.execute("INSERT OR REPLACE INTO provider_state (provider, status, note) VALUES ('model_events',"
                     " 'active', ?)", (f"promoted {model_id}@{version}",))
    return {"model_id": model_id, "version": version, "approved_by": approved_by, "approved_at": now}


def rollback(conn, model_id: str, to_version: str, reason: str) -> dict:
    row = conn.execute("SELECT * FROM model_registry WHERE model_id=? AND version=?", (model_id, to_version)).fetchone()
    if row is None:
        raise LookupError(to_version)
    open_promo = conn.execute(
        "SELECT * FROM model_promotions WHERE model_id=? AND revoked_at IS NULL ORDER BY id DESC LIMIT 1",
        (model_id,)).fetchone()
    now = utc_iso(datetime.now(timezone.utc))
    with write_transaction(conn):
        conn.execute("UPDATE model_registry SET status='retired' WHERE model_id=? AND status='active'", (model_id,))
        conn.execute("UPDATE model_registry SET status='active' WHERE model_id=? AND version=?", (model_id, to_version))
        if open_promo:
            conn.execute("UPDATE model_promotions SET revoked_at=?, revoked_reason=? WHERE id=?",
                         (now, reason, open_promo["id"]))
    return {"model_id": model_id, "active_version": to_version, "revoked_promotion": open_promo["id"] if open_promo else None}


def _criteria_failures(metrics: dict, c: dict) -> list[str]:
    """Every declared, machine-checkable criterion. (`manual_approval` is enforced
    by the approver check in `promote`; `note` is documentation.)"""
    fails = []
    if metrics.get("train_samples", 0) < c["min_train_samples"]:
        fails.append(f"train samples {metrics.get('train_samples', 0)} < {c['min_train_samples']}")
    if metrics.get("test_samples", 0) < c["min_test_samples"]:
        fails.append(f"test samples {metrics.get('test_samples', 0)} < {c['min_test_samples']}")
    if (metrics.get("improvement") or 0) < c["min_improvement_over_best_baseline_accuracy"]:
        fails.append("improvement over best baseline below declared minimum")
    err = metrics.get("calibration_error")
    if err is None or err > c["max_calibration_error"]:
        fails.append("calibration error missing or above maximum")
    if (metrics.get("coverage") or 0) < c["min_coverage"]:
        fails.append("coverage below minimum")
    if c.get("require_calibrated_probabilities") and metrics.get("calibrated") is not True:
        fails.append("probabilities not calibrated")
    return fails


__all__ = ["PROMOTION_CRITERIA", "RegistryModel", "active_models", "promote", "register_candidate",
           "resolve_models", "rollback", "PersistenceBaseline"]
