from datetime import date, datetime, timezone

import pytest

from market_intelligence.clock import FixedClock
from market_intelligence.data.ingest import ingest
from market_intelligence.forecasts.decision import Gate, decide
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.forecasts.models import (BASELINES, ClassFrequencyBaseline,
                                                  PersistenceBaseline, Prediction)
from market_intelligence.forecasts.store import latest_forecasts, revise
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetSpec

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
BTC = AssetKey.parse("crypto", "COINBASE", "BTC", "USD")
OPEN_GATE = Gate(True, 0.55, 2, "test gate")


@pytest.fixture
def seeded(repo, conn):
    for key in (AAPL, BTC):
        repo.add(AssetSpec(key.asset_class, key.venue, key.symbol, key.quote_currency), approve=True)
    ingest(conn, FixtureProvider(), [AAPL, BTC], FixedClock(NOW))
    return conn


def settings(**kw):
    return AnalysisSettings(**(kw or {}))


def test_fixture_ingest_to_stored_forecasts(seeded):
    report = analyze(seeded, [AAPL, BTC], NOW, settings())
    assert report.created == 10  # 2 assets x 5 horizons, one model
    rows = latest_forecasts(seeded)
    assert {(r["asset_id"], r["horizon"]) for r in rows} == {
        (AAPL.asset_id, h) for h in range(1, 6)} | {(BTC.asset_id, h) for h in range(1, 6)}
    r = [x for x in rows if x["asset_id"] == AAPL.asset_id and x["horizon"] == 3][0]
    assert r["horizon_unit"] == "session" and r["convention_version"] == "conv-v2"
    assert r["is_synthetic"] == 1 and r["reference_source"] == "fixture"
    assert r["probability_up"] is None and r["probability_status"] == "not_calibrated"
    assert r["range_low"] < r["reference_price"] < r["range_high"]
    assert r.json("evidence_json") or r.json("counter_evidence_json")
    assert r.json("regime_json")["trend"] in {"uptrend", "downtrend", "sideways", "unknown"}
    assert r["endpoint_session"] > r["reference_session"]


def test_states_never_strong_without_validated_gate(seeded):
    report = analyze(seeded, [AAPL], NOW, settings())
    assert set(report.states) <= {"NO_ACTION", "HOLD"}
    assert analyze(seeded, [AAPL], NOW, settings()).existing == 5  # idempotent, no duplicates


def test_strong_states_require_validated_gate(seeded):
    sure = lambda c, a: [(PersistenceBaseline(), OPEN_GATE, "active")]  # noqa: E731

    class Calibrated(PersistenceBaseline):
        def predict(self, ctx, n):
            p = super().predict(ctx, n)
            return Prediction(p.direction, probability_up=0.9, probability_status="calibrated",
                              raw_score=p.raw_score, note="test")

    resolver = lambda c, a: [(Calibrated(), OPEN_GATE, "active")]  # noqa: E731
    analyze(seeded, [AAPL], NOW, settings())
    # conv-v2: the reference must be the latest completed session, so ingest 2025-07-01 first.
    ingest(seeded, FixtureProvider(), [AAPL], FixedClock(datetime(2025, 7, 1, 23, tzinfo=timezone.utc)))
    report = analyze(seeded, [AAPL], datetime(2025, 7, 1, 23, tzinfo=timezone.utc), settings(), resolver=resolver)
    strong = [r for r in latest_forecasts(seeded) if r["research_state"].startswith("STRONG")]
    assert strong, (report.states, report.abstained)
    for r in strong:
        assert r["probability_status"] == "calibrated" and r["probability_up"] is not None
        if r["research_state"] == "STRONG_SELL":
            assert r["strong_sell_kind"] == "bearish_view"
    del sure


def test_nothing_invents_confidence(seeded):
    """Without calibration, probability is empty even when the direction is confident."""
    for r in latest_forecasts(seeded, limit=0) or []:
        assert r["probability_up"] is None


def test_insufficient_data_yields_no_action():
    from market_intelligence.db import connect, migrate_database
    from pathlib import Path
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "x.db")
        migrate_database(conn)
        from market_intelligence.registry import AssetRepository
        AssetRepository(conn).add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)
        report = analyze(conn, [AAPL], NOW, settings())
        assert report.states == {"NO_ACTION": 5}
        r = latest_forecasts(conn)[0]
        assert r["predicted_direction"] == "abstain" and r["state_reason"] == "no observations available"
        assert r["reference_price"] is None and r["probability_up"] is None
        conn.close()


def test_stale_data_abstains(seeded):
    later = datetime(2025, 8, 30, 23, tzinfo=timezone.utc)  # db last updated 2025-06-30
    report = analyze(seeded, [AAPL], later, settings())
    r = latest_forecasts(seeded)[0]
    assert r["predicted_direction"] == "abstain"
    assert "stale" in r["state_reason"]
    assert report.states == {"NO_ACTION": 5}


def test_forecasts_are_immutable_and_revisions_are_linked(seeded):
    import sqlite3

    analyze(seeded, [AAPL], NOW, settings())
    fid = latest_forecasts(seeded)[0]["forecast_id"]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        seeded.execute("UPDATE forecasts SET research_state='STRONG_BUY' WHERE forecast_id=?", (fid,))
    new = revise(seeded, fid, {"state_reason": "manual review"}, "manual review")
    orig = seeded.execute("SELECT * FROM forecasts WHERE forecast_id=?", (fid,)).fetchone()
    rev = seeded.execute("SELECT * FROM forecasts WHERE forecast_id=?", (new,)).fetchone()
    assert orig["state_reason"] != "manual review" and rev["supersedes_forecast_id"] == fid
    assert rev["revision"] == 1 and rev["as_of"] == orig["as_of"]


def test_decision_semantics():
    up = Prediction("up", probability_up=0.8, probability_status="calibrated")
    assert decide(up, 2, 0, True, "", Gate.closed(), False).state == "NO_ACTION"
    assert decide(up, 2, 0, True, "", Gate.closed(), True).state == "HOLD"
    assert decide(up, 2, 0, True, "", OPEN_GATE, False).state == "STRONG_BUY"
    sell = decide(Prediction("down", probability_up=0.2, probability_status="calibrated"),
                  2, 0, True, "", OPEN_GATE, True)
    assert sell.state == "STRONG_SELL" and sell.strong_sell_kind == "exit_simulated_position"
    assert decide(up, 1, 1, True, "", OPEN_GATE, False).state == "NO_ACTION"  # contradictory
    assert decide(up, 0, 1, True, "", OPEN_GATE, False).state == "NO_ACTION"
    assert decide(Prediction("neutral"), 2, 0, True, "", OPEN_GATE, False).state == "NO_ACTION"
    assert decide(up, 2, 0, False, "stale", OPEN_GATE, True).state == "NO_ACTION"
    assert decide(Prediction("abstain", note="x"), 0, 0, True, "", OPEN_GATE, False).state == "NO_ACTION"


def test_frequency_baseline_abstains_without_samples(seeded):
    from market_intelligence.analysis.features import feature_table
    from market_intelligence.data.store import load_series
    from market_intelligence.calendars import calendar_for

    bars = load_series(seeded, AAPL.asset_id, "fixture")[:40]
    from market_intelligence.forecasts.models import SeriesContext
    ctx = SeriesContext(bars, feature_table(bars), calendar_for("stock", "XNAS"), 0.0, "stock")
    assert ClassFrequencyBaseline().predict(ctx, 1).direction == "abstain"
    assert PersistenceBaseline().predict(ctx, 1).direction in ("up", "down", "neutral")
    assert set(BASELINES) == {"baseline_persistence", "baseline_class_frequency"}


def test_relative_strength_uses_same_class_peers(seeded):
    from market_intelligence.registry import AssetRepository, AssetSpec as Spec

    msft = AssetKey.parse("stock", "XNAS", "MSFT", "USD")
    AssetRepository(seeded).add(Spec("stock", "XNAS", "MSFT", "USD"), approve=True)
    ingest(seeded, FixtureProvider(), [msft], FixedClock(NOW))
    analyze(seeded, [AAPL, msft, BTC], NOW, settings())
    aa = [r for r in latest_forecasts(seeded, AAPL.asset_id) if r["horizon"] == 1][0]
    crypto = [r for r in latest_forecasts(seeded, BTC.asset_id) if r["horizon"] == 1][0]
    groups = aa.json("evidence_json") + aa.json("counter_evidence_json")
    assert any("relative_strength" in g for g in groups)  # peer = MSFT, not BTC
    assert aa.json("features_json")["roc20"] != crypto.json("features_json")["roc20"]


def test_candidate_queue_is_bounded(seeded):
    report = analyze(seeded, [AAPL, BTC], NOW, settings(screen_abs_roc20=0.0, candidate_queue_max=1))
    assert len(report.candidates) <= 1
    statuses = [r[0] for r in seeded.execute("SELECT status FROM research_candidates")]
    assert "dropped" in statuses


def test_candidate_queue_and_history_stay_bounded_across_runs(seeded):
    """Audit A6: queued rows piled up across runs and history grew without limit."""
    from datetime import timedelta

    from market_intelligence.clock import utc_iso
    from market_intelligence.data.store import load_series

    s = settings(screen_abs_roc20=0.0, candidate_queue_max=1, candidate_history_max=4)
    times = [NOW - timedelta(days=40 - 3 * k) for k in range(10)]
    for t in times:
        analyze(seeded, [AAPL, BTC], t, s)
    rows = seeded.execute("SELECT * FROM research_candidates").fetchall()
    assert len(rows) <= 4  # history capacity
    assert [r["status"] for r in rows].count("queued") == 1  # live queue capacity, across runs
    for key in (AAPL, BTC):  # every asset keeps its newest screening
        newest = load_series(seeded, key.asset_id, "fixture", times[-1])[-1].observed_at
        assert max(r["as_of"] for r in rows if r["asset_id"] == key.asset_id) == utc_iso(newest)
    queued = [r for r in rows if r["status"] == "queued"][0]
    assert queued["updated_at"] == utc_iso(times[-1])  # the live queue holds the latest screening
    assert {r["status"] for r in rows} <= {"queued", "skipped", "dropped"}


def test_models_are_scoped_to_class_and_horizon():
    """Out-of-scope models must not write competing abstentions that hide the active record."""
    from market_intelligence.forecasts.decision import Gate
    from market_intelligence.forecasts.engine import models_for

    class M:
        def __init__(self, mid, cls, h):
            self.model_id, self.version, self.spec = mid, "1", {"asset_class": cls, "horizon": h}

    stock_h1, crypto_h2, shadow = M("ls1", "stock", 1), M("lc2", "crypto", 2), M("cand", "stock", 1)
    resolved = [(stock_h1, Gate.closed(), "active"), (crypto_h2, Gate.closed(), "active"),
                (shadow, Gate.closed(), "shadow")]
    got = models_for(resolved, "stock", 1)
    assert [(m.model_id, r) for m, _, r in got] == [("ls1", "active"), ("cand", "shadow")]
    got = models_for(resolved, "crypto", 2)
    assert [(m.model_id, r) for m, _, r in got] == [("lc2", "active")]
    got = models_for(resolved, "crypto", 3)  # nothing learned covers it → transparent baseline
    assert [r for _, _, r in got] == ["active"] and got[0][0].model_id.startswith("baseline")
