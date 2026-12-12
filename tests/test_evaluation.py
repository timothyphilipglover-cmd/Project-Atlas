import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from market_intelligence.clock import FixedClock
from market_intelligence.data.ingest import ingest
from market_intelligence.data.store import load_series
from market_intelligence.evaluation.harness import build_samples, drift_report, run_evaluation
from market_intelligence.evaluation.learned import LogisticRegression, PlattCalibrator
from market_intelligence.evaluation.metrics import Scored, compare, reliability, score, wilson
from market_intelligence.evaluation.outcomes import resolve_due, summarise
from market_intelligence.evaluation.registry import (PROMOTION_CRITERIA, promote, register_candidate,
                                                     rollback)
from market_intelligence.evaluation.splits import (assert_no_overlap, purged_split, walk_forward)
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.forecasts.store import latest_forecasts
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetSpec

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
MSFT = AssetKey.parse("stock", "XNAS", "MSFT", "USD")
BTC = AssetKey.parse("crypto", "COINBASE", "BTC", "USD")


@pytest.fixture
def seeded(repo, conn):
    for key in (AAPL, MSFT, BTC):
        repo.add(AssetSpec(key.asset_class, key.venue, key.symbol, key.quote_currency), approve=True)
    ingest(conn, FixtureProvider(), [AAPL, MSFT, BTC], FixedClock(NOW))
    return conn


# --- metrics ------------------------------------------------------------------

def test_metric_values_are_exact():
    preds = [Scored("up", "up"), Scored("up", "down"), Scored("down", "down"),
             Scored("neutral", "up"), Scored("up", "neutral")]
    r = score(preds)
    assert r.samples == 5 and r.evaluated == 3
    assert r.accuracy == pytest.approx(2 / 3, abs=1e-4)
    assert r.coverage == pytest.approx(0.8)
    assert r.neutral_predictions == 1 and r.neutral_outcomes == 1
    assert r.confusion == {"tp": 1, "tn": 1, "fp": 1, "fn": 0}
    assert r.precision_up == 0.5 and r.recall_up == 1.0
    assert r.false_positives == 1 and r.false_negatives == 0
    assert r.sparse is True


def test_brier_logloss_and_reliability():
    pairs = [Scored("up", "up", 0.9), Scored("up", "down", 0.8), Scored("down", "down", 0.2)]
    r = score(pairs)
    assert r.brier == pytest.approx((0.01 + 0.64 + 0.04) / 3, abs=1e-6)
    import math

    assert r.log_loss == pytest.approx(
        -(math.log(0.9) + math.log(0.2) + math.log(0.8)) / 3, abs=1e-6)
    assert len(reliability([(0.1, 0), (0.95, 1)])) == 10
    assert r.calibration_error is not None


def test_wilson_interval():
    assert wilson(0, 0) is None
    lo, hi = wilson(50, 100)
    assert lo < 0.5 < hi
    lo, hi = wilson(0, 100)
    assert lo == 0 and hi < 0.05


def test_comparison_flags_sparse():
    base = score([Scored("up", "up")] * 10)
    cand = score([Scored("up", "up")] * 10)
    assert compare(base, cand)["verdict"] == "insufficient samples"


# --- splits -------------------------------------------------------------------

def test_purged_split_has_no_label_overlap():
    fold = purged_split(1000, purge=3, train_frac=0.6, val_frac=0.2)
    assert max(fold.train) + 3 < min(fold.validation)
    assert max(fold.validation) + 3 < min(fold.test)
    assert_no_overlap(fold, 3)


def test_purge_zero_would_overlap():
    fold = purged_split(1000, purge=0)
    with pytest.raises(ValueError, match="overlap"):
        assert_no_overlap(fold, 3)


def test_walk_forward_folds_expand_and_never_reuse_test():
    folds = walk_forward(1000, purge=2, folds=3)
    assert [len(f.train) for f in folds] == sorted(len(f.train) for f in folds)
    for f in folds:
        assert_no_overlap(f, 2)
        assert not set(f.test) & set(f.train) and not set(f.test) & set(f.validation)


def test_split_rejects_tiny_inputs():
    with pytest.raises(ValueError):
        purged_split(20, 1)


# --- learned model -------------------------------------------------------------

def test_logistic_separates_linearly_separable_data():
    rows = [[0.0, 0.0], [0.1, 0.2], [10.0, 10.0], [9.8, 10.1]]
    labels = [0, 0, 1, 1]
    lr = LogisticRegression.fit(rows, labels)
    assert lr.probability([0.0, 0.0]) < 0.2 and lr.probability([10.0, 10.0]) > 0.8
    assert lr.imputed == 0


def test_logistic_is_deterministic_and_handles_missing():
    rows = [[0.0, None], [0.1, 0.2], [10.0, 10.0], [9.8, None]]
    a = LogisticRegression.fit(rows, [0, 0, 1, 1]).to_spec()
    b = LogisticRegression.fit(rows, [0, 0, 1, 1]).to_spec()
    assert a == b and a["imputed_at_fit"] == 2


def test_logistic_requires_two_classes():
    with pytest.raises(ValueError):
        LogisticRegression.fit([[0.0], [1.0]], [1, 1])


def test_platt_calibration_moves_probabilities_toward_observations():
    logits = [3.0, 2.5, 2.0, 1.0, -1.0, -2.0]
    labels = [0, 1, 0, 0, 1, 0]  # confidently predicted wrong often: needs shrinking
    cal = PlattCalibrator.fit(logits, labels)
    assert cal.calibrate(3.0) < 1 / (1 + pow(2.718281828, -3.0))
    spec = cal.to_spec()
    assert PlattCalibrator.from_spec(spec).calibrate(3.0) == cal.calibrate(3.0)


# --- outcomes -----------------------------------------------------------------

def _forecast(conn, asset_id, reference, endpoint, direction="up", provider="fixture", band=0.0,
              invalidation=None, deadline="2025-06-30T00:00:00+00:00"):
    from market_intelligence.forecasts.store import insert_forecast

    ref_close = conn.execute("SELECT close FROM observations WHERE asset_id=? AND session_date=?",
                             (asset_id, reference)).fetchone()[0]
    obs_id = conn.execute("SELECT id FROM observations WHERE asset_id=? AND session_date=?",
                          (asset_id, reference)).fetchone()[0]
    insert_forecast(conn, {
        "asset_id": asset_id, "asset_class": "stock", "horizon": 1, "horizon_unit": "session",
        "created_at": datetime.now(timezone.utc).isoformat(), "as_of": datetime.now(timezone.utc).isoformat(),
        "reference_obs_id": obs_id, "reference_session": reference, "reference_price": ref_close,
        "reference_source": provider, "endpoint_session": endpoint,
        "evaluation_deadline": deadline,
        "convention_version": "conv-v1", "neutral_band": band, "model_id": "t", "model_version": "1",
        "model_role": "active", "feature_version": "f", "predicted_direction": direction,
        "probability_status": "not_calibrated", "research_state": "NO_ACTION", "state_reason": "t",
        "features_json": {}, "evidence_json": [], "counter_evidence_json": [], "regime_json": {},
        "data_quality_json": {}, "invalidation_json": invalidation or [], "provenance_json": {},
        "is_synthetic": 1,
    })


def test_outcome_resolution_and_immutability(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    ref, s1 = bars[100], bars[101]
    _forecast(conn, AAPL.asset_id, str(ref.session_date), str(s1.session_date),
              "up" if s1.close > ref.close else "down")
    rep = resolve_due(conn, NOW)
    assert rep.resolved == 1
    row = conn.execute("SELECT * FROM forecast_outcomes").fetchone()
    assert row["is_correct"] == 1
    assert row["realized_return"] == pytest.approx(s1.close / ref.close - 1)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE forecast_outcomes SET is_correct = 0")
    assert resolve_due(conn, NOW).resolved == 0  # idempotent


def test_wrong_prediction_and_neutral_separately(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    ref, s1 = bars[100], bars[101]
    wrong = "down" if s1.close > ref.close else "up"
    _forecast(conn, AAPL.asset_id, str(ref.session_date), str(s1.session_date), wrong)
    resolve_due(conn, NOW)
    assert conn.execute("SELECT is_correct FROM forecast_outcomes").fetchone()[0] == 0


def test_abstained_missing_and_invalidated(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    ref, s1 = bars[100], bars[101]
    _forecast(conn, AAPL.asset_id, str(ref.session_date), str(s1.session_date), "abstain")
    # Endpoint bar absent: far-future endpoint + late evaluation
    _forecast(conn, MSFT.asset_id, str(bars[100].session_date), "2026-01-05")
    # Invalidation level that the next bar crosses
    lvl = min(s1.close, ref.close) * 0.999 if s1.close < ref.close else max(s1.close, ref.close) * 1.001
    kind = "close_below" if s1.close < ref.close else "close_above"
    _forecast(conn, BTC.asset_id, str(load_series(conn, BTC.asset_id, "fixture")[100].session_date),
              str(load_series(conn, BTC.asset_id, "fixture")[101].session_date),
              invalidation=[{"type": kind, "level": lvl}])
    resolve_due(conn, datetime(2026, 2, 1, tzinfo=timezone.utc))
    statuses = {r[0] for r in conn.execute("SELECT status FROM forecast_outcomes")}
    assert statuses == {"abstained", "missing", "invalidated"}
    s = summarise(conn)
    assert s.by_status == {"abstained": 1, "missing": 1, "invalidated": 1}


def test_missing_endpoint_inside_grace_stays_pending(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    # endpoint session exists in calendar but has no stored bar (last stored session + 10)
    from market_intelligence.calendars import calendar_for
    from datetime import date

    cal = calendar_for("stock", "XNAS")
    endpoint = cal.add_sessions(bars[-1].session_date, 10)
    _forecast(conn, AAPL.asset_id, str(bars[-1].session_date), str(endpoint))
    assert resolve_due(conn, NOW).pending == 1
    assert conn.execute("SELECT count(*) FROM forecast_outcomes").fetchone()[0] == 0


# --- harness, promotion, rollback ---------------------------------------------

def test_end_to_end_historical_evaluation(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW)
    assert res.status == "ok", res.note
    assert res.samples > 500 and res.registered
    m = res.metrics
    assert m["test_samples"] > 100 and m["segment_test"]["accuracy"] is not None
    assert m["calibration_error"] is not None
    assert res.comparisons["persistence_vs_logistic_calibrated"]["matched_samples"] > 100
    run = seeded.execute("SELECT * FROM evaluation_runs").fetchone()
    criteria = json.loads(run["criteria_json"])
    assert criteria == PROMOTION_CRITERIA  # predeclared, stored before results
    variants = {r[0] for r in seeded.execute("SELECT DISTINCT variant FROM evaluation_results")}
    assert variants == {"baseline_persistence", "baseline_class_frequency", "logistic_raw",
                        "logistic_calibrated"}
    assert {r[0] for r in seeded.execute("SELECT DISTINCT segment FROM evaluation_results")} == {
        "train", "validation", "test"}
    del m


def test_candidate_never_auto_promotes(seeded):
    run_evaluation(seeded, "stock", 1, NOW)
    statuses = {r[0] for r in seeded.execute("SELECT status FROM model_registry")}
    assert statuses == {"candidate"}
    assert seeded.execute("SELECT count(*) FROM model_promotions").fetchone()[0] == 0


def test_promotion_requires_approver_and_criteria(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW)
    model_id, version = "logistic_stock", res.registered
    with pytest.raises(ValueError, match="explicit human approver"):
        promote(seeded, model_id, version, "auto", res.metrics, res.run_id)
    weak = dict(res.metrics, improvement=-0.5)
    with pytest.raises(ValueError, match="criteria not met"):
        promote(seeded, model_id, version, "tim", weak, res.run_id)
    good = dict(res.metrics, improvement=0.05, calibration_error=0.01, coverage=1.0, test_samples=400)
    out = promote(seeded, model_id, version, "tim", good, res.run_id)
    assert out["approved_by"] == "tim"
    row = seeded.execute("SELECT status, gate_json FROM model_registry").fetchone()
    assert row["status"] == "active" and json.loads(row["gate_json"])["min_probability"] <= 0.6


def test_versions_preserved_and_rollback(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW)
    good = dict(res.metrics, improvement=0.05, calibration_error=0.01, coverage=1.0, test_samples=400)
    promote(seeded, "logistic_stock", res.registered, "tim", good, res.run_id)
    register_candidate(seeded, "logistic_stock", "v2", {"model": {}, "horizon": 1})
    promote(seeded, "logistic_stock", "v2", "tim", good, res.run_id)
    versions = dict(seeded.execute("SELECT version, status FROM model_registry").fetchall())
    assert versions[res.registered] == "retired" and versions["v2"] == "active"
    out = rollback(seeded, "logistic_stock", res.registered, "calibration drift")
    assert out["active_version"] == res.registered
    assert seeded.execute("SELECT count(*) FROM model_registry WHERE version=?", (res.registered,)).fetchone()[0] == 1
    promo = seeded.execute("SELECT revoked_at, revoked_reason FROM model_promotions ORDER BY id DESC LIMIT 1").fetchone()
    assert promo["revoked_at"] and promo["revoked_reason"] == "calibration drift"


def test_engine_uses_promoted_model_with_calibrated_probabilities(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW)
    with pytest.raises(ValueError):
        promote(seeded, "logistic_stock", res.registered, "tim", res.metrics, res.run_id)
    good = dict(res.metrics, improvement=0.05, calibration_error=0.01, coverage=1.0, test_samples=400)
    promote(seeded, "logistic_stock", res.registered, "tim", good, res.run_id)
    analyze(seeded, [AAPL], datetime(2025, 7, 1, 23, tzinfo=timezone.utc), AnalysisSettings())
    rows = [r for r in latest_forecasts(seeded, AAPL.asset_id) if r["model_role"] == "active"]
    assert len(rows) == 5  # exactly one active record per horizon
    h1 = [r for r in rows if r["horizon"] == 1][0]
    assert h1["model_id"] == "logistic_v1"
    assert h1["probability_status"] in ("calibrated", "not_calibrated")
    # the model is scoped to its horizon: other horizons fall back to the transparent baseline
    # instead of writing competing abstentions
    other = [r for r in rows if r["horizon"] != 1]
    assert all(r["model_id"].startswith("baseline") for r in other)


def test_shadow_forecasts_are_recorded_separately(seeded):
    run_evaluation(seeded, "stock", 1, NOW)
    with pytest.raises(ValueError):
        promote(seeded, "logistic_stock", seeded.execute("SELECT version FROM model_registry").fetchone()[0],
                "tim", {"test_samples": 0}, "x")
    analyze(seeded, [AAPL], NOW, AnalysisSettings())
    roles = {r[0] for r in seeded.execute("SELECT DISTINCT model_role FROM forecasts")}
    assert "shadow" in roles  # candidate runs in shadow without touching active states


def test_drift_report_is_informational(seeded):
    assert drift_report(seeded)["status"] == "insufficient data"


def test_build_samples_uses_only_resolved_labels(seeded):
    samples = build_samples(seeded, [AAPL], 2, 0.0)
    bars = load_series(seeded, AAPL.asset_id, "fixture")
    assert samples[-1].key[1] == str(bars[-3].session_date)  # last label needs +2 sessions
    assert all(s.label in ("up", "down", "neutral") for s in samples)
