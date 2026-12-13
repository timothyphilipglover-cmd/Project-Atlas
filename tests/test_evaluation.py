import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from market_intelligence.clock import FixedClock
from market_intelligence.data.ingest import ingest
from market_intelligence.data.store import load_series
from market_intelligence.evaluation.harness import build_samples, drift_report, run_evaluation
from market_intelligence.evaluation.learned import LogisticRegression, PlattCalibrator
from market_intelligence.evaluation.metrics import Scored, compare, compare_best, reliability, score, wilson
from market_intelligence.evaluation.outcomes import resolve_due, summarise
from market_intelligence.evaluation.registry import (PROMOTION_CRITERIA, promote, register_candidate,
                                                     rollback)
from market_intelligence.evaluation.splits import Fold, LeakageError, assert_no_overlap, walk_forward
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


def test_best_baseline_comparison_uses_the_strongest_baseline_on_matched_samples():
    realized = ["up", "up", "down", "up", "down"]
    cand = [Scored(p, r) for p, r in zip(["up", "down", "down", "down", "up"], realized)]
    persistence = [Scored(p, r) for p, r in zip(["down", "down", "up", "up", "neutral"], realized)]
    frequency = [Scored(p, r) for p, r in zip(["up", "up", "up", "up", "up"], realized)]
    out = compare_best(cand, {"baseline_persistence": persistence, "baseline_class_frequency": frequency})
    # sample 5 is excluded: persistence made no directional call there
    assert out["matched_samples"] == 4
    assert out["baselines"] == {"baseline_persistence": 0.25, "baseline_class_frequency": 0.75}
    assert out["best_baseline"] == "baseline_class_frequency"
    assert out["candidate_accuracy"] == 0.5 and out["delta"] == -0.25


# --- splits -------------------------------------------------------------------
# Splits work on TIME, not row positions: samples from several assets share a
# timestamp, and a label is only known at its endpoint time (audit finding A1).

DAY0 = datetime(2024, 1, 1, 21, tzinfo=timezone.utc)


def pooled(n_dates=100, assets=3, horizon=5):
    """`assets` samples per date; each label becomes known `horizon` dates later."""
    as_of, label_at = [], []
    for d in range(n_dates):
        for _ in range(assets):
            as_of.append(DAY0 + timedelta(days=d))
            label_at.append(DAY0 + timedelta(days=d + horizon))
    return as_of, label_at


def dates(idx, as_of):
    return sorted({(as_of[i] - DAY0).days for i in idx})


def test_walk_forward_purges_by_label_time_not_rows():
    as_of, label_at = pooled()
    folds = walk_forward(as_of, label_at, folds=2, test_frac=0.3, val_share=0.25)
    # Hand-derived: 100 dates, test region = dates 70..99 in two blocks of 15.
    # Fold 1: validation window 53..69, train window 0..52. Purge: a train label
    # (d+5) must be known before day 53 -> d <= 47; a validation label before
    # day 70 -> d <= 64.
    assert [(len(f.train), len(f.validation), len(f.test)) for f in folds] == [(144, 36, 45), (177, 48, 45)]
    f1 = folds[0]
    assert dates(f1.train, as_of) == list(range(0, 48))
    assert dates(f1.validation, as_of) == list(range(53, 65))
    assert dates(f1.test, as_of) == list(range(70, 85))
    assert f1.purged == {"train": 15, "validation": 15}


def test_walk_forward_never_splits_a_timestamp_across_segments():
    as_of, label_at = pooled(n_dates=101, assets=4, horizon=1)
    for f in walk_forward(as_of, label_at, folds=3):
        segs = [set(dates(x, as_of)) for x in (f.train, f.validation, f.test)]
        assert not (segs[0] & segs[1]) and not (segs[1] & segs[2]) and not (segs[0] & segs[2])


def test_walk_forward_folds_expand_and_test_blocks_are_disjoint():
    as_of, label_at = pooled()
    folds = walk_forward(as_of, label_at, folds=3)
    assert [len(f.train) for f in folds] == sorted(len(f.train) for f in folds)
    tests = [set(f.test) for f in folds]
    assert not (tests[0] & tests[1]) and not (tests[1] & tests[2]) and not (tests[0] & tests[2])
    for f in folds:
        assert_no_overlap(f, as_of, label_at)


def test_embargo_widens_the_gap_beyond_the_purge():
    as_of, label_at = pooled()
    f1 = walk_forward(as_of, label_at, folds=2, test_frac=0.3, val_share=0.25, embargo=2)[0]
    # labels must now be known 2 dates before the next segment starts
    assert dates(f1.train, as_of)[-1] == 45 and dates(f1.validation, as_of)[-1] == 62


def test_overlap_guard_rejects_a_leaky_fold():
    as_of, label_at = pooled()
    # train ends on day 52 whose label (day 57) is known after validation starts (day 53)
    leaky = Fold(0, train=list(range(0, 53 * 3)), validation=list(range(53 * 3, 65 * 3)),
                 test=list(range(70 * 3, 85 * 3)))
    with pytest.raises(LeakageError, match="train"):
        assert_no_overlap(leaky, as_of, label_at)


def test_split_rejects_too_few_dates():
    as_of, label_at = pooled(n_dates=12, assets=5)
    with pytest.raises(ValueError, match="too few dates"):
        walk_forward(as_of, label_at, folds=3)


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


def test_abstained_expired_and_invalidated(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    ref, s1 = bars[100], bars[101]
    _forecast(conn, AAPL.asset_id, str(ref.session_date), str(s1.session_date), "abstain")
    # Data stops before the endpoint (no bar at or after it): expired after grace
    _forecast(conn, MSFT.asset_id, str(bars[100].session_date), "2026-01-05")
    # Invalidation level that the next bar crosses
    lvl = min(s1.close, ref.close) * 0.999 if s1.close < ref.close else max(s1.close, ref.close) * 1.001
    kind = "close_below" if s1.close < ref.close else "close_above"
    _forecast(conn, BTC.asset_id, str(load_series(conn, BTC.asset_id, "fixture")[100].session_date),
              str(load_series(conn, BTC.asset_id, "fixture")[101].session_date),
              invalidation=[{"type": kind, "level": lvl}])
    rep = resolve_due(conn, datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert (rep.abstained, rep.expired, rep.invalidated, rep.missing, rep.resolved) == (1, 1, 1, 0, 0)
    statuses = {r[0] for r in conn.execute("SELECT status FROM forecast_outcomes")}
    assert statuses == {"abstained", "expired", "invalidated"}
    s = summarise(conn)
    assert s.by_status == {"abstained": 1, "expired": 1, "invalidated": 1}
    row = conn.execute("SELECT * FROM forecast_outcomes WHERE status='expired'").fetchone()
    assert row["is_correct"] is None and row["realized_direction"] is None and "no observation" in row["note"]


def test_missing_means_a_gap_while_later_data_exists(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    saturday = next(bars[i].session_date + timedelta(days=1) for i in range(100, 120)
                    if bars[i].session_date.weekday() == 4)
    # endpoint on a date with no stored bar, but the source has bars after it
    _forecast(conn, AAPL.asset_id, str(bars[100].session_date), str(saturday))
    rep = resolve_due(conn, NOW)
    assert (rep.missing, rep.expired) == (1, 0)
    assert conn.execute("SELECT status FROM forecast_outcomes").fetchone()[0] == "missing"


def test_expiry_waits_for_the_grace_period(seeded):
    conn = seeded
    bars = load_series(conn, AAPL.asset_id, "fixture")
    from market_intelligence.calendars import calendar_for

    cal = calendar_for("stock", "XNAS")
    endpoint = cal.add_sessions(bars[-1].session_date, 1)
    _forecast(conn, AAPL.asset_id, str(bars[-1].session_date), str(endpoint))
    inside = cal.session_close_utc(cal.add_sessions(endpoint, 2))
    after = cal.session_close_utc(cal.add_sessions(endpoint, 3))
    assert resolve_due(conn, inside).pending == 1
    assert resolve_due(conn, after).expired == 1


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
    res = run_evaluation(seeded, "stock", 1, NOW, folds=3)
    assert res.status == "ok", res.note
    assert res.registered
    m = res.metrics
    assert m["folds"] == 3 and m["segment_test"]["accuracy"] is not None
    assert m["calibration_error"] is not None and m["calibrated"] is True
    run = seeded.execute("SELECT * FROM evaluation_runs").fetchone()
    criteria = json.loads(run["criteria_json"])
    assert criteria == PROMOTION_CRITERIA  # predeclared, stored before results
    manifest = json.loads(run["manifest_json"])
    assert manifest["folds"] == 3 and len(manifest["fold_windows"]) == 3  # what actually ran
    assert manifest["purge"] == "label known before next segment starts" and manifest["embargo"] == 0
    variants = {r[0] for r in seeded.execute("SELECT DISTINCT variant FROM evaluation_results")}
    assert variants == {"baseline_persistence", "baseline_class_frequency", "logistic_raw",
                        "logistic_calibrated"}
    segments = {r[0] for r in seeded.execute("SELECT DISTINCT segment FROM evaluation_results")}
    assert segments == {f"f{k}:{seg}" for k in (1, 2, 3) for seg in ("train", "validation", "test")} | {"oos:test"}
    # criteria judge the registered model = the last fold's model on ITS held-out test block
    assert m["test_samples"] == manifest["fold_windows"][-1]["test"]["samples"]
    assert m["train_samples"] == manifest["fold_windows"][-1]["train"]["samples"]


def test_harness_folds_never_leak_labels_across_pooled_mixed_venue_assets(repo, conn):
    """Regression for audit A1: six fixture stocks on XNAS, XNYS, XETR and XTKS.
    Endpoints are recomputed here from the exchange calendars, independently of
    the harness, and every earlier-segment label must be known before the next
    segment's first forecast time."""
    from market_intelligence.calendars import calendar_for
    from market_intelligence.evaluation.harness import plan_folds
    from market_intelligence.fixtures import SAMPLE_ASSETS, read_asset_fixture

    stocks = [s for s in read_asset_fixture(SAMPLE_ASSETS) if s.asset_class == "stock"]
    repo.add_many(stocks, approve=True)
    keys = [AssetKey.parse(s.asset_class, s.venue, s.symbol, s.quote_currency) for s in stocks]
    assert {k.venue for k in keys} >= {"XNAS", "XTKS", "XETR"}
    ingest(conn, FixtureProvider(), keys, FixedClock(NOW))
    by_id = {k.asset_id: calendar_for(k.asset_class, k.venue) for k in keys}
    for h in (1, 5):
        samples = build_samples(conn, keys, h, 0.0)
        folds = plan_folds(samples, folds=3)

        def forecast_time(i):
            s = samples[i]
            return by_id[s.asset_id].session_close_utc(date.fromisoformat(s.session_date))

        def label_time(i):
            s = samples[i]
            cal = by_id[s.asset_id]
            return cal.session_close_utc(cal.add_sessions(date.fromisoformat(s.session_date), h))

        for f in folds:
            for earlier, later in ((f.train, f.validation), (f.validation, f.test), (f.train, f.test)):
                assert max(label_time(i) for i in earlier) < min(forecast_time(i) for i in later), (h, f.index)


def test_calibration_error_is_measured_on_held_out_test_data(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW, folds=3)
    rows = {(r["segment"], r["variant"]): json.loads(r["metrics_json"]) for r in seeded.execute(
        "SELECT segment, variant, metrics_json FROM evaluation_results WHERE run_id=?", (res.run_id,))}
    test_err = rows[("f3:test", "logistic_calibrated")]["calibration_error"]
    val_err = rows[("f3:validation", "logistic_calibrated")]["calibration_error"]
    assert test_err != val_err  # otherwise this test could not tell which one was used
    assert res.metrics["calibration_error"] == test_err


def test_improvement_is_measured_against_the_best_baseline(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW, folds=3)
    best = res.comparisons["best_baseline"]
    assert set(best["baselines"]) == {"baseline_persistence", "baseline_class_frequency"}
    assert best["baseline_accuracy"] == max(best["baselines"].values())
    assert res.metrics["improvement"] == best["delta"]


def test_evaluation_reports_too_few_dates_clearly(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW, folds=40)
    assert res.status == "failed" and "too few" in res.note


def test_reruns_with_different_fold_settings_get_distinct_run_ids(seeded):
    a = run_evaluation(seeded, "stock", 1, NOW, folds=2)
    b = run_evaluation(seeded, "stock", 1, NOW, folds=3)
    c = run_evaluation(seeded, "stock", 1, NOW, folds=3, embargo=2)
    assert {a.status, b.status, c.status} == {"ok"}
    assert len({a.run_id, b.run_id, c.run_id}) == 3 and len({a.registered, b.registered, c.registered}) == 3


PASSING = dict(improvement=0.05, calibration_error=0.01, coverage=1.0, test_samples=400, train_samples=400,
               calibrated=True)


def fabricated_run(conn, spec: dict, version: str, asset_class="stock", horizon=1, criteria=None,
                   dataset=None, **over):
    """TEST FIXTURE ONLY: write an evaluation run whose STORED metrics satisfy every
    declared criterion, and register a candidate that cites it. Production code has
    no way to do this; promotion mechanics tests need a passing run and the fixture
    data (honestly) never produces one."""
    run_id = f"ev_test_{version}"
    metrics = dict(PASSING, **over)
    test_dataset = dataset or {
        "validated": True, "eligible": True, "point_in_time": True,
        "series": [{"data_status": "historical", "blockers": []}],
    }
    conn.execute(
        "INSERT INTO evaluation_runs (run_id, created_at, kind, manifest_json, criteria_json, model_id,"
        " model_version, horizon, asset_class, samples, status, metrics_json, comparisons_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, "2025-06-30T23:00:00+00:00",
         "historical", json.dumps({"note": "TEST FIXTURE: fabricated", "dataset": test_dataset}),
         json.dumps(criteria or PROMOTION_CRITERIA), f"logistic_{asset_class}", version, horizon, asset_class, 800,
         "ok", json.dumps(metrics), "{}"))
    register_candidate(conn, f"logistic_{asset_class}", version,
                       dict(spec, asset_class=asset_class, horizon=horizon, evaluation_run=run_id))
    return run_id


@pytest.fixture
def real_spec(seeded):
    res = run_evaluation(seeded, "stock", 1, NOW)
    assert res.status == "ok", res.note
    spec = json.loads(seeded.execute("SELECT spec_json FROM model_registry WHERE version=?",
                                     (res.registered,)).fetchone()[0])
    return res, spec


def active(conn) -> dict:
    return {r["version"]: r["gate_json"] for r in conn.execute("SELECT * FROM model_registry WHERE status='active'")}


def test_promotion_reloads_metrics_from_the_stored_run_and_takes_none_from_the_caller(real_spec, seeded):
    res, _ = real_spec
    stored = json.loads(seeded.execute("SELECT metrics_json FROM evaluation_runs WHERE run_id=?",
                                       (res.run_id,)).fetchone()[0])
    assert stored == json.loads(json.dumps(res.metrics))
    with pytest.raises(TypeError):
        promote(seeded, "logistic_stock", res.registered, "tim", dict(res.metrics, **PASSING), res.run_id)
    # Synthetic fixture runs cannot qualify for promotion, regardless of their metrics.
    with pytest.raises(ValueError, match="criteria not met.*validated dataset"):
        promote(seeded, "logistic_stock", res.registered, "tim")


@pytest.mark.parametrize(("dataset", "blocker"), [
    ({"validated": False, "eligible": True, "point_in_time": True,
      "series": [{"data_status": "historical"}]}, "did not use a validated dataset"),
    ({"validated": True, "eligible": False, "point_in_time": True,
      "series": [{"data_status": "historical"}]}, "not eligible"),
    ({"validated": True, "eligible": True, "point_in_time": False,
      "series": [{"data_status": "historical"}]}, "not point-in-time suitable"),
    ({"validated": True, "eligible": True, "point_in_time": True,
      "series": [{"data_status": "synthetic"}]}, "synthetic or missing dataset series"),
])
def test_promotion_rejects_nonvalidated_or_synthetic_dataset(real_spec, seeded, dataset, blocker):
    _, spec = real_spec
    fabricated_run(seeded, spec, "unsafe", dataset=dataset)
    with pytest.raises(ValueError, match=blocker):
        promote(seeded, "logistic_stock", "unsafe", "tim")
    assert seeded.execute("SELECT count(*) FROM model_promotions").fetchone()[0] == 0


def test_stored_evaluation_results_are_write_once(real_spec, seeded):
    res, _ = real_spec
    for sql in ("UPDATE evaluation_runs SET metrics_json='{}' WHERE run_id=?",
                "UPDATE evaluation_runs SET criteria_json='{}' WHERE run_id=?",
                "UPDATE evaluation_runs SET status='running' WHERE run_id=?"):
        with pytest.raises(sqlite3.IntegrityError, match="write-once"):
            seeded.execute(sql, (res.run_id,))


def test_a_run_vouches_only_for_the_model_it_evaluated(real_spec, seeded):
    res, spec = real_spec
    register_candidate(seeded, "logistic_stock", "copy", spec, cues={"metrics": dict(res.metrics, **PASSING)})
    with pytest.raises(ValueError, match="evaluated logistic_stock@"):
        promote(seeded, "logistic_stock", "copy", "tim")


def test_every_declared_criterion_is_enforced(real_spec, seeded):
    _, spec = real_spec
    fabricated_run(seeded, spec, "few-train", train_samples=10)
    fabricated_run(seeded, spec, "uncalibrated", calibrated=False)
    fabricated_run(seeded, spec, "odd-criteria", criteria=dict(PROMOTION_CRITERIA, max_drawdown=0.1))
    register_candidate(seeded, "logistic_stock", "orphan", dict(spec, evaluation_run="no-such-run"))
    with pytest.raises(ValueError, match="train samples 10 < 300"):
        promote(seeded, "logistic_stock", "few-train", "tim")
    with pytest.raises(ValueError, match="not calibrated"):
        promote(seeded, "logistic_stock", "uncalibrated", "tim")
    with pytest.raises(ValueError, match="max_drawdown.*not enforced"):
        promote(seeded, "logistic_stock", "odd-criteria", "tim")
    with pytest.raises(ValueError, match="unknown evaluation run"):
        promote(seeded, "logistic_stock", "orphan", "tim")
    assert seeded.execute("SELECT count(*) FROM model_promotions").fetchone()[0] == 0


def test_cli_promotion_ignores_fabricated_registry_notes(tmp_path, capsys):
    from market_intelligence.cli import main
    from market_intelligence.db import connect, migrate_database
    from market_intelligence.paths import db_path
    from market_intelligence.registry import AssetRepository

    d = tmp_path / "data"
    d.mkdir()
    conn = connect(db_path(d))
    migrate_database(conn)
    repo = AssetRepository(conn, max_assets=50)
    for key in (AAPL, MSFT):
        repo.add(AssetSpec(key.asset_class, key.venue, key.symbol, key.quote_currency), approve=True)
    ingest(conn, FixtureProvider(), [AAPL, MSFT], FixedClock(NOW))
    res = run_evaluation(conn, "stock", 1, NOW)
    spec = json.loads(conn.execute("SELECT spec_json FROM model_registry WHERE version=?",
                                   (res.registered,)).fetchone()[0])
    # the audit A3 hole: notes claiming passing metrics used to be promoted on trust
    register_candidate(conn, "logistic_stock", "approved-copy", spec,
                       cues={"metrics": dict(res.metrics, **PASSING)})
    conn.close()
    for version in ("approved-copy", res.registered):
        assert main(["--data-dir", str(d), "models", "promote", "logistic_stock", version,
                     "--approve", "--approved-by", "tester"]) == 5
        assert "criteria not met" in capsys.readouterr().err
    conn = connect(db_path(d))
    assert conn.execute("SELECT count(*) FROM model_promotions").fetchone()[0] == 0
    conn.close()


def test_candidate_never_auto_promotes(seeded):
    run_evaluation(seeded, "stock", 1, NOW)
    statuses = {r[0] for r in seeded.execute("SELECT status FROM model_registry")}
    assert statuses == {"candidate"}
    assert seeded.execute("SELECT count(*) FROM model_promotions").fetchone()[0] == 0


def test_promotion_requires_an_explicit_approver(real_spec, seeded):
    _, spec = real_spec
    fabricated_run(seeded, spec, "v1")
    with pytest.raises(ValueError, match="explicit human approver"):
        promote(seeded, "logistic_stock", "v1", "auto")
    out = promote(seeded, "logistic_stock", "v1", "tim")
    assert out["approved_by"] == "tim" and active(seeded) == {"v1": None}
    promo = seeded.execute("SELECT * FROM model_promotions").fetchone()
    assert promo["evaluation_run_id"] == "ev_test_v1"
    assert json.loads(promo["metrics_json"]) == PASSING  # what the run stored, not what anyone passed


def test_promotion_retires_only_models_of_the_same_class_and_horizon(real_spec, seeded):
    _, spec = real_spec
    fabricated_run(seeded, spec, "s1-a")
    fabricated_run(seeded, spec, "s5", horizon=5)
    fabricated_run(seeded, spec, "c1", asset_class="crypto")
    fabricated_run(seeded, spec, "s1-b")
    for v in ("s1-a", "s5", "c1"):
        promote(seeded, f"logistic_{'crypto' if v == 'c1' else 'stock'}", v, "tim")
    assert set(active(seeded)) == {"s1-a", "s5", "c1"}
    promote(seeded, "logistic_stock", "s1-b", "tim")
    assert set(active(seeded)) == {"s1-b", "s5", "c1"}
    last = seeded.execute("SELECT * FROM model_promotions ORDER BY id DESC LIMIT 1").fetchone()
    assert (last["previous_model_id"], last["previous_version"]) == ("logistic_stock", "s1-a")


def test_gate_comes_from_the_registered_gate_json(real_spec, seeded):
    from market_intelligence.evaluation.registry import active_models

    _, spec = real_spec
    fabricated_run(seeded, spec, "gated")
    fabricated_run(seeded, spec, "ungated", horizon=2)
    with pytest.raises(ValueError, match="min_probability"):
        promote(seeded, "logistic_stock", "gated", "tim", gate={"min_probability": 0.4, "min_supporting_groups": 2})
    with pytest.raises(ValueError, match="gate"):
        promote(seeded, "logistic_stock", "gated", "tim", gate={"min_probability": 0.6})
    promote(seeded, "logistic_stock", "gated", "tim", gate={"min_probability": 0.62, "min_supporting_groups": 3})
    promote(seeded, "logistic_stock", "ungated", "tim")
    gates = {m.version: g for m, g, role in active_models(seeded, include_shadow=False)}
    assert (gates["gated"].validated, gates["gated"].min_probability, gates["gated"].min_supporting_groups) == \
        (True, 0.62, 3)
    assert gates["ungated"].validated is False  # no declared gate: strong states stay disabled
    promo = seeded.execute("SELECT criteria_json FROM model_promotions WHERE version='gated'").fetchone()[0]
    assert json.loads(promo)["gate"] == {"min_probability": 0.62, "min_supporting_groups": 3}
    # a malformed or unknown-key gate fails closed instead of falling back to invented numbers
    for bad in ('{"type": "ridge", "min_probability": 0.55, "min_supporting_groups": 2}', "not json"):
        seeded.execute("UPDATE model_registry SET gate_json=? WHERE version='gated'", (bad,))
        gates = {m.version: g for m, g, role in active_models(seeded, include_shadow=False)}
        assert gates["gated"].validated is False


def test_rollback_is_scoped_revokes_the_right_promotion_and_keeps_history(real_spec, seeded):
    _, spec = real_spec
    for v, h in (("a", 1), ("b", 1), ("h5", 5)):
        fabricated_run(seeded, spec, v, horizon=h)
    gate = {"min_probability": 0.6, "min_supporting_groups": 2}
    promote(seeded, "logistic_stock", "a", "tim", gate=gate)
    promote(seeded, "logistic_stock", "h5", "tim")
    promote(seeded, "logistic_stock", "b", "tim")
    assert set(active(seeded)) == {"b", "h5"}
    out = rollback(seeded, "logistic_stock", "a", "calibration drift")
    assert out["active_version"] == "a"
    assert active(seeded) == {"a": json.dumps(gate), "h5": None}  # its own recorded gate comes back
    promos = {r["version"]: r for r in seeded.execute("SELECT * FROM model_promotions")}
    assert promos["b"]["revoked_reason"] == "calibration drift" and promos["b"]["revoked_at"]
    assert promos["h5"]["revoked_at"] is None and promos["a"]["revoked_at"] is None
    assert seeded.execute("SELECT count(*) FROM model_registry").fetchone()[0] == 4  # versions preserved
    fabricated_run(seeded, spec, "never")
    with pytest.raises(ValueError, match="never promoted"):
        rollback(seeded, "logistic_stock", "never", "try to bypass review")


def test_engine_uses_promoted_model_with_calibrated_probabilities(real_spec, seeded, monkeypatch):
    from test_forecast_engine import _nonsynthetic_test_history

    _nonsynthetic_test_history(monkeypatch, "current")
    _, spec = real_spec
    fabricated_run(seeded, spec, "eng")
    promote(seeded, "logistic_stock", "eng", "tim", gate={"min_probability": 0.6, "min_supporting_groups": 2})
    # conv-v2: the reference must be the latest completed session, so ingest 2025-07-01 first.
    ingest(seeded, FixtureProvider(), [AAPL], FixedClock(datetime(2025, 7, 1, 23, tzinfo=timezone.utc)))
    analyze(seeded, [AAPL], datetime(2025, 7, 1, 23, tzinfo=timezone.utc), AnalysisSettings())
    rows = [r for r in latest_forecasts(seeded, AAPL.asset_id) if r["model_role"] == "active"]
    assert len(rows) == 5  # exactly one active record per horizon
    h1 = [r for r in rows if r["horizon"] == 1][0]
    assert h1["model_id"] == "logistic_v1" and h1["model_version"] == "eng"
    assert h1["probability_status"] in ("calibrated", "not_calibrated")
    # the model is scoped to its horizon: other horizons fall back to the transparent baseline
    # instead of writing competing abstentions
    other = [r for r in rows if r["horizon"] != 1]
    assert all(r["model_id"].startswith("baseline") for r in other)


def test_shadow_forecasts_are_recorded_separately(seeded):
    run_evaluation(seeded, "stock", 1, NOW)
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


def test_cli_promote_preview_validates_the_declared_gate(real_spec, seeded, tmp_path, capsys):
    from market_intelligence.cli import main
    from market_intelligence.paths import db_path

    _, spec = real_spec
    fabricated_run(seeded, spec, "preview")
    d = tmp_path / "copy"
    d.mkdir()
    seeded.execute(f"VACUUM INTO '{db_path(d)}'")
    assert main(["--data-dir", str(d), "models", "promote", "logistic_stock", "preview",
                 "--gate-min-probability", "0.4", "--gate-min-groups", "2"]) == 3
    assert "Blocking: gate min_probability" in capsys.readouterr().err
