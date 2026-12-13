"""Model registry: active/shadow candidates, manual promotion, rollback.

Promotion criteria are declared here once and recorded on every evaluation run
BEFORE results are computed. Nothing self-promotes; `promote` requires an
explicit approver string from the CLI (--approve).

Promotion takes NO metrics from its caller. Everything it judges (the run, the
criteria declared for it, the metrics it stored) is reloaded from the database
via the model's own spec, and the run must have evaluated exactly this model
version. Every declared criterion is enforced; an unrecognised one blocks
promotion rather than being silently ignored.

Scope: one active model per (asset class, horizon), read from the model spec.
Promotion and rollback only ever retire models in the same scope.

Research gate: the thresholds for STRONG states come only from a gate the
approver declares at promotion (stored in gate_json and in the promotion record).
There is no default number. Without a declared, valid gate the model is active
but its gate is closed, so strong states stay disabled.
"""

from __future__ import annotations

import json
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
# Keys that are documentation, or enforced outside the metric checks.
_NOT_METRIC_CRITERIA = {"note", "manual_approval"}
GATE_KEYS = ("min_probability", "min_supporting_groups")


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


def validate_gate(gate: object) -> dict:
    """A research gate must declare exactly its thresholds, each in a sane range."""
    if not isinstance(gate, dict) or set(gate) != set(GATE_KEYS):
        raise ValueError(f"gate must declare exactly {', '.join(GATE_KEYS)}")
    p, g = gate["min_probability"], gate["min_supporting_groups"]
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0.5 < p < 1:
        raise ValueError("gate min_probability must be a number between 0.5 and 1 (exclusive)")
    if isinstance(g, bool) or not isinstance(g, int) or not 1 <= g <= 10:
        raise ValueError("gate min_supporting_groups must be an integer from 1 to 10")
    return {"min_probability": float(p), "min_supporting_groups": g}


def gate_from_json(text: str | None, source: str) -> Gate:
    """The registered gate, or a CLOSED gate if none was declared or it is malformed."""
    if not text:
        return Gate.closed()
    try:
        g = validate_gate(json.loads(text))
    except (TypeError, ValueError):
        return Gate.closed()
    return Gate(True, g["min_probability"], g["min_supporting_groups"], source)


def model_scope(spec: dict) -> tuple:
    return spec.get("asset_class"), spec.get("horizon")


def _active_in_scope(conn, scope: tuple) -> list:
    return [r for r in conn.execute("SELECT * FROM model_registry WHERE status='active' ORDER BY model_id, version")
            if model_scope(json.loads(r["spec_json"])) == scope]


def active_models(conn, include_shadow: bool = True) -> list[tuple[RegistryModel, Gate, str]]:
    out = []
    rows = conn.execute("SELECT * FROM model_registry WHERE status='active'").fetchall()
    for r in rows:
        spec = json.loads(r["spec_json"])
        spec["version"] = r["version"]
        gate = gate_from_json(r["gate_json"], f"gate declared at promotion of {r['model_id']}@{r['version']}")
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


def promotion_review(conn, model_id: str, version: str) -> dict:
    """Everything promotion decides from, reloaded from the database. Returns the
    run id, its declared criteria, its stored metrics and every blocking failure."""
    row = conn.execute("SELECT * FROM model_registry WHERE model_id=? AND version=?", (model_id, version)).fetchone()
    if row is None:
        raise LookupError(f"{model_id}@{version} not registered")
    spec = json.loads(row["spec_json"])
    scope = model_scope(spec)
    run_id = spec.get("evaluation_run")
    review = {"model_id": model_id, "version": version, "status": row["status"], "scope": scope,
              "run_id": run_id, "criteria": None, "metrics": None, "failures": []}
    fails = review["failures"]
    if row["status"] not in ("candidate", "active"):
        fails.append(f"{model_id}@{version} is {row['status']}")
    if None in scope:
        fails.append("model scope (asset class and horizon) is not declared in its spec")
    run = conn.execute("SELECT * FROM evaluation_runs WHERE run_id=?", (run_id,)).fetchone() if run_id else None
    if run is None:
        fails.append(f"unknown evaluation run {run_id!r}; promotion must cite the run that produced the model")
        return review
    if run["status"] != "ok":
        fails.append(f"evaluation run {run_id} has status {run['status']}")
    if (run["model_id"], run["model_version"]) != (model_id, version):
        fails.append(f"evaluation run {run_id} evaluated {run['model_id']}@{run['model_version']}, "
                     f"not {model_id}@{version}")
    if (run["asset_class"], run["horizon"]) != scope:
        fails.append(f"evaluation run {run_id} covers {run['asset_class']}/h{run['horizon']}, not the model's scope")
    manifest = json.loads(run["manifest_json"] or "{}")
    dataset = manifest.get("dataset") or {}
    if dataset.get("validated") is not True:
        fails.append(f"evaluation run {run_id} did not use a validated dataset")
    if dataset.get("eligible") is not True:
        fails.append(f"evaluation run {run_id} dataset was not eligible for validated evaluation")
    if dataset.get("point_in_time") is not True:
        fails.append(f"evaluation run {run_id} dataset is not point-in-time suitable")
    series = dataset.get("series") or []
    if not series or any(s.get("data_status") == "synthetic" for s in series):
        fails.append(f"evaluation run {run_id} contains synthetic or missing dataset series")
    review["criteria"] = json.loads(run["criteria_json"])
    if not run["metrics_json"]:
        fails.append(f"evaluation run {run_id} stored no metrics (created before metrics were stored); re-run it")
        return review
    review["metrics"] = json.loads(run["metrics_json"])
    fails.extend(_criteria_failures(review["metrics"], review["criteria"]))
    return review


def promote(conn, model_id: str, version: str, approved_by: str, gate: dict | None = None) -> dict:
    """Activate a candidate after human approval. Metrics and criteria are NOT
    parameters: they are reloaded from the stored evaluation run."""
    if not approved_by or approved_by in ("auto", "system"):
        raise ValueError("promotion requires an explicit human approver")
    review = promotion_review(conn, model_id, version)
    if review["failures"]:
        raise ValueError("criteria not met: " + "; ".join(review["failures"]))
    declared_gate = validate_gate(gate) if gate is not None else None
    now = utc_iso(datetime.now(timezone.utc))
    with write_transaction(conn):
        prev = [p for p in _active_in_scope(conn, review["scope"]) if (p["model_id"], p["version"]) != (model_id, version)]
        for p in prev:
            conn.execute("UPDATE model_registry SET status='retired' WHERE model_id=? AND version=?",
                         (p["model_id"], p["version"]))
        conn.execute("UPDATE model_registry SET status='active', gate_json=? WHERE model_id=? AND version=?",
                     (json.dumps(declared_gate) if declared_gate else None, model_id, version))
        conn.execute(
            "INSERT INTO model_promotions (model_id, version, previous_model_id, previous_version,"
            " approved_by, approved_at, criteria_json, metrics_json, evaluation_run_id)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (model_id, version, prev[0]["model_id"] if prev else None, prev[0]["version"] if prev else None,
             approved_by, now, json.dumps(dict(review["criteria"], gate=declared_gate)),
             json.dumps(review["metrics"]), review["run_id"]))
        conn.execute("INSERT OR REPLACE INTO provider_state (provider, status, note) VALUES ('model_events',"
                     " 'active', ?)", (f"promoted {model_id}@{version}",))
    return {"model_id": model_id, "version": version, "approved_by": approved_by, "approved_at": now,
            "scope": {"asset_class": review["scope"][0], "horizon": review["scope"][1]},
            "gate": declared_gate, "evaluation_run": review["run_id"],
            "retired": [f"{p['model_id']}@{p['version']}" for p in prev]}


def rollback(conn, model_id: str, to_version: str, reason: str) -> dict:
    """Re-activate a previously PROMOTED version in its own scope, with the gate it
    was promoted with. Only models in that scope are retired, and only their open
    promotions are revoked. Rollback cannot activate a never-reviewed candidate."""
    row = conn.execute("SELECT * FROM model_registry WHERE model_id=? AND version=?", (model_id, to_version)).fetchone()
    if row is None:
        raise LookupError(to_version)
    if conn.execute("SELECT 1 FROM model_promotions WHERE model_id=? AND version=?",
                    (model_id, to_version)).fetchone() is None:
        raise ValueError(f"{model_id}@{to_version} was never promoted; use `mi models promote` instead")
    scope = model_scope(json.loads(row["spec_json"]))
    now = utc_iso(datetime.now(timezone.utc))
    revoked = None
    with write_transaction(conn):
        for p in _active_in_scope(conn, scope):
            if (p["model_id"], p["version"]) == (model_id, to_version):
                continue
            conn.execute("UPDATE model_registry SET status='retired' WHERE model_id=? AND version=?",
                         (p["model_id"], p["version"]))
            open_promo = conn.execute(
                "SELECT id FROM model_promotions WHERE model_id=? AND version=? AND revoked_at IS NULL"
                " ORDER BY id DESC LIMIT 1", (p["model_id"], p["version"])).fetchone()
            if open_promo:
                conn.execute("UPDATE model_promotions SET revoked_at=?, revoked_reason=? WHERE id=?",
                             (now, reason, open_promo["id"]))
                revoked = open_promo["id"]
        conn.execute("UPDATE model_registry SET status='active' WHERE model_id=? AND version=?", (model_id, to_version))
    return {"model_id": model_id, "active_version": to_version, "revoked_promotion": revoked,
            "scope": {"asset_class": scope[0], "horizon": scope[1]}}


def _criteria_failures(metrics: dict, c: dict) -> list[str]:
    """Every declared criterion. (`manual_approval` is enforced by the approver
    check in `promote`; `note` is documentation.) A criterion this code does not
    know is reported as a failure, never ignored."""
    fails = [f"declared criterion {k!r} is not enforced by this version; refusing to promote"
             for k in sorted(set(c) - _NOT_METRIC_CRITERIA - set(PROMOTION_CRITERIA))]
    missing = sorted(set(PROMOTION_CRITERIA) - _NOT_METRIC_CRITERIA - set(c))
    if missing:
        return fails + [f"run did not declare criteria {missing}; re-run the evaluation"]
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


__all__ = ["PROMOTION_CRITERIA", "RegistryModel", "active_models", "gate_from_json", "promote",
           "promotion_review", "register_candidate", "resolve_models", "rollback", "validate_gate",
           "PersistenceBaseline"]
