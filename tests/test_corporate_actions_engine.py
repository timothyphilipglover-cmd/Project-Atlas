"""Corporate actions in the forecast engine and the outcome evaluator.

Every price here is a made-up test value, not market data."""

import math
from datetime import date, datetime, timezone

import pytest

from market_intelligence.calendars import calendar_for
from market_intelligence.clock import FixedClock
from market_intelligence.data.corporate_actions import import_actions
from market_intelligence.data.manual_import import import_csv
from market_intelligence.evaluation.outcomes import resolve_due
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.forecasts.store import insert_forecast, latest_forecasts
from market_intelligence.registry import AssetKey, AssetSpec

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
HEADER = "date,open,high,low,close,volume\n"
ACTIONS = "ex_date,type,ratio,amount,currency,price_factor,description\n"
SESSIONS = calendar_for("stock", "XNAS").sessions(date(2024, 5, 1), date(2025, 6, 30))[-300:]


def wave(i):
    """Made-up underlying price path (adjusted basis)."""
    return 100 + 8 * math.sin(i / 9) + 0.05 * i


def load(conn, tmp_path, ex_index, closes=None, actions=None, name="a"):
    """Store ~300 unadjusted made-up bars; prices before SESSIONS[ex_index] are twice the
    adjusted path, as after a 2-for-1 split. Optionally record actions (CSV rows)."""
    rows = []
    for i, d in enumerate(SESSIONS):
        c = round(closes[i] if closes else wave(i) * (2 if i < ex_index else 1), 4)
        rows.append(f"{d},{c},{c * 1.01:.4f},{c * 0.99:.4f},{c},1000\n")
    f = tmp_path / f"{name}.csv"
    f.write_text(HEADER + "".join(rows))
    import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    if actions is not None:
        g = tmp_path / f"{name}_acts.csv"
        g.write_text(ACTIONS + "".join(actions))
        import_actions(conn, g, AAPL, "own records", True, date(2024, 1, 1), date(2025, 6, 30), FixedClock(NOW))


@pytest.fixture
def stock(repo):
    repo.add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)


def forecast_h1(conn):
    return [r for r in latest_forecasts(conn) if r["horizon"] == 1][0]


def test_recorded_split_is_applied_to_features_and_recorded_in_provenance(stock, conn, tmp_path):
    ex = len(SESSIONS) - 10
    load(conn, tmp_path, ex, actions=[f"{SESSIONS[ex]},split,2,,,,2-for-1\n"])
    analyze(conn, [AAPL], NOW, AnalysisSettings())
    r = forecast_h1(conn)
    prov = r.json("provenance_json")
    action_id = conn.execute("SELECT id FROM corporate_actions").fetchone()[0]
    assert prov["series"]["adjustment"] == "none"
    assert prov["series"]["applied_actions"] == [action_id]
    assert prov["series"]["version"].startswith("adj-1:") and prov["series"]["restarted_at"] is None
    # The reference price is the raw stored close of the last bar.
    last = conn.execute("SELECT close FROM observations ORDER BY session_date DESC LIMIT 1").fetchone()[0]
    assert r["reference_price"] == last
    # The made-up path moves a few percent; an unadjusted 2-for-1 would show about -50%.
    assert abs(r.json("features_json")["roc20"]) < 0.3


def test_without_the_action_the_same_bars_show_the_drop(repo, tmp_path):
    from market_intelligence.db import connect, migrate_database

    results = {}
    for label, acts in (("with", True), ("without", False)):
        c = connect(tmp_path / f"{label}.db")
        migrate_database(c)
        from market_intelligence.registry import AssetRepository
        AssetRepository(c, max_assets=50).add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)
        ex = len(SESSIONS) - 10
        d = tmp_path / label
        d.mkdir()
        load(c, d, ex, actions=[f"{SESSIONS[ex]},split,2,,,,2-for-1\n"] if acts else None)
        analyze(c, [AAPL], NOW, AnalysisSettings())
        r = forecast_h1(c)
        results[label] = (r.json("features_json")["roc20"], r.json("provenance_json")["series"])
        c.close()
    assert abs(results["with"][0]) < 0.3
    assert results["without"][0] < -0.4  # the unrecorded 2-for-1 looks like a -50% move
    assert results["without"][1]["applied_actions"] == []
    assert results["with"][1]["version"] != results["without"][1]["version"]


def test_action_without_a_price_factor_restarts_the_series_and_abstains(stock, conn, tmp_path):
    ex = len(SESSIONS) - 5
    load(conn, tmp_path, ex, closes=[wave(i) for i in range(len(SESSIONS))],
         actions=[f"{SESSIONS[ex]},spin_off,,,,,SpinCo distributed (made up)\n"])
    report = analyze(conn, [AAPL], NOW, AnalysisSettings())
    r = forecast_h1(conn)
    prov = r.json("provenance_json")
    assert prov["series"]["restarted_at"] == str(SESSIONS[ex]) and prov["series"]["applied_actions"] == []
    assert prov["bars_used"] == 5
    assert r["predicted_direction"] == "abstain" and "critical features missing" in r["state_reason"]
    assert report.abstained == [AAPL.asset_id]


def test_series_without_actions_is_unchanged_and_records_its_basis(stock, conn, tmp_path):
    load(conn, tmp_path, 0, closes=[wave(i) for i in range(len(SESSIONS))])
    analyze(conn, [AAPL], NOW, AnalysisSettings())
    prov = forecast_h1(conn).json("provenance_json")
    assert prov["bars_used"] == len(SESSIONS)
    assert prov["series"]["applied_actions"] == [] and prov["series"]["restarted_at"] is None


def test_missing_series_records_an_empty_series_block(stock, conn):
    analyze(conn, [AAPL], NOW, AnalysisSettings())
    prov = forecast_h1(conn).json("provenance_json")
    assert prov["series"] == {"adjustment": None, "version": None, "applied_actions": [], "restarted_at": None}


# --- outcomes -------------------------------------------------------------------------

JUNE = ["2025-06-02", "2025-06-03", "2025-06-04", "2025-06-05", "2025-06-06", "2025-06-09"]


def june(conn, tmp_path, closes, actions):
    f = tmp_path / "j.csv"
    f.write_text(HEADER + "".join(f"{d},{c},{c},{c},{c},1000\n" for d, c in zip(JUNE, closes)))
    import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    g = tmp_path / "ja.csv"
    g.write_text(ACTIONS + "".join(actions))
    import_actions(conn, g, AAPL, "own records", True, date(2025, 6, 1), date(2025, 6, 30), FixedClock(NOW))


def seed_forecast(conn, ref, end, direction, invalidation=None):
    obs = conn.execute("SELECT id, close FROM observations WHERE session_date=?", (ref,)).fetchone()
    insert_forecast(conn, {
        "asset_id": AAPL.asset_id, "asset_class": "stock", "horizon": 2, "horizon_unit": "session",
        "created_at": NOW.isoformat(), "as_of": f"{ref}T20:00:00+00:00", "reference_obs_id": obs["id"],
        "reference_session": ref, "reference_price": obs["close"], "reference_source": "manual",
        "endpoint_session": end, "evaluation_deadline": "2025-06-20T00:00:00+00:00",
        "convention_version": "conv-v2", "neutral_band": 0.001, "model_id": "t", "model_version": "1",
        "model_role": "active", "feature_version": "f", "predicted_direction": direction,
        "probability_status": "not_calibrated", "research_state": "NO_ACTION", "state_reason": "t",
        "features_json": {}, "evidence_json": [], "counter_evidence_json": [], "regime_json": {},
        "data_quality_json": {}, "invalidation_json": invalidation or [], "provenance_json": {},
        "is_synthetic": 0,
    })


def test_split_outcome_keeps_raw_endpoint_price_and_does_not_trip_invalidation(stock, conn, tmp_path):
    june(conn, tmp_path, [100, 101, 50.5, 51, 52], [f"{JUNE[2]},split,2,,,,2-for-1\n"])
    seed_forecast(conn, JUNE[1], JUNE[3], "up", [{"type": "close_below", "level": 95}])
    assert resolve_due(conn, NOW).resolved == 1
    o = conn.execute("SELECT * FROM forecast_outcomes").fetchone()
    assert o["endpoint_price"] == 51  # the raw stored close
    assert o["realized_return"] == pytest.approx(51 / 50.5 - 1)
    assert "price-adjusted for split ratio 2" in o["note"]


def test_split_outcome_still_invalidates_on_a_real_adjusted_break(stock, conn, tmp_path):
    june(conn, tmp_path, [100, 101, 45, 51, 52], [f"{JUNE[2]},split,2,,,,2-for-1\n"])
    seed_forecast(conn, JUNE[1], JUNE[3], "up", [{"type": "close_below", "level": 95}])
    assert resolve_due(conn, NOW).invalidated == 1  # 45 * 2 = 90 < 95


def test_cash_dividend_is_noted_but_not_applied(stock, conn, tmp_path):
    june(conn, tmp_path, [100, 101, 100, 102, 103], [f"{JUNE[2]},cash_dividend,,0.5,USD,,quarterly\n"])
    seed_forecast(conn, JUNE[1], JUNE[3], "up")
    assert resolve_due(conn, NOW).resolved == 1
    o = conn.execute("SELECT * FROM forecast_outcomes").fetchone()
    assert o["realized_return"] == pytest.approx(102 / 101 - 1)
    assert f"cash dividend ex {JUNE[2]} not included (price return)" in o["note"]


def test_neutral_outcome_note_keeps_the_adjustment_note(stock, conn, tmp_path):
    june(conn, tmp_path, [100, 101, 50.5, 51, 52], [f"{JUNE[2]},split,2,,,,2-for-1\n"])
    seed_forecast(conn, JUNE[1], JUNE[3], "neutral")
    resolve_due(conn, NOW)
    o = conn.execute("SELECT note FROM forecast_outcomes").fetchone()
    assert o["note"].startswith("neutral prediction or outcome; reported separately; price-adjusted for split")


def test_provider_adjusted_series_is_used_as_delivered(stock, conn, tmp_path):
    """Prices declared split-adjusted are already comparable; recorded actions do not re-apply."""
    f = tmp_path / "adj.csv"
    f.write_text(HEADER + "".join(f"{d},{c},{c},{c},{c},1000\n" for d, c in zip(JUNE, [100, 101, 102, 103, 104])))
    import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="split")
    g = tmp_path / "adj_acts.csv"
    g.write_text(ACTIONS + f"{JUNE[2]},split,2,,,,2-for-1\n")
    import_actions(conn, g, AAPL, "own records", True, date(2025, 6, 1), date(2025, 6, 30), FixedClock(NOW))
    seed_forecast(conn, JUNE[1], JUNE[3], "up")
    assert resolve_due(conn, NOW).resolved == 1
    o = conn.execute("SELECT realized_return, note FROM forecast_outcomes").fetchone()
    assert o["realized_return"] == pytest.approx(103 / 101 - 1)
    assert not o["note"]  # nothing applied, nothing to explain


def test_unknown_factor_voids_before_invalidation_is_considered(stock, conn, tmp_path):
    june(conn, tmp_path, [100, 101, 90, 91, 92], [f"{JUNE[2]},spin_off,,,,,SpinCo (made up)\n"])
    seed_forecast(conn, JUNE[1], JUNE[3], "down", [{"type": "close_below", "level": 95}])
    rep = resolve_due(conn, NOW)
    o = conn.execute("SELECT status, note FROM forecast_outcomes").fetchone()
    assert (rep.void, rep.invalidated, o["status"]) == (1, 0, "void")
    assert "no known price factor" in o["note"]


def test_action_without_factor_outside_the_window_does_not_void(stock, conn, tmp_path):
    june(conn, tmp_path, [100, 101, 102, 103, 104], [f"{JUNE[4]},spin_off,,,,,later (made up)\n"])
    seed_forecast(conn, JUNE[1], JUNE[3], "up")
    rep = resolve_due(conn, NOW)
    assert (rep.resolved, rep.void) == (1, 0)
