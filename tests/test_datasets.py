"""Dataset integrity: manifests, quality reports, corporate actions and late corrections.

Every price here is a made-up test value or synthetic fixture data; none is market data.
Each test runs in its own temporary database (see conftest.py)."""

import hashlib
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from market_intelligence.clock import FixedClock
from market_intelligence.data.corporate_actions import adjusted_series, import_actions
from market_intelligence.data.ingest import ingest
from market_intelligence.data.manifest import build_manifest
from market_intelligence.data.manual_import import ImportRefused, import_csv
from market_intelligence.data.quality import quality_report
from market_intelligence.data.store import load_series
from market_intelligence.db import connect, migrate_database
from market_intelligence.errors import DatasetBlocked
from market_intelligence.evaluation.outcomes import resolve_due
from market_intelligence.providers import FixtureProvider
from market_intelligence.providers.manual_csv import ManualCsvProvider
from market_intelligence.registry import AssetKey, AssetRepository, AssetSpec

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
MSFT = AssetKey.parse("stock", "XNAS", "MSFT", "USD")
BTC = AssetKey.parse("crypto", "COINBASE", "BTC", "USD")
HEADER = "date,open,high,low,close,volume\n"
ACTIONS = "ex_date,type,ratio,amount,currency,price_factor,description\n"
# Consecutive XNAS sessions, June 2025.
JUNE = ["2025-06-02", "2025-06-03", "2025-06-04", "2025-06-05", "2025-06-06", "2025-06-09"]


def add(repo, *keys):
    for k in keys:
        repo.add(AssetSpec(k.asset_class, k.venue, k.symbol, k.quote_currency), approve=True)


def bar(d, c, v=1000, adj=None):
    row = f"{d},{c},{c * 1.01:.4f},{c * 0.99:.4f},{c},{v}"
    return row + (f",{adj}" if adj else "") + "\n"


def write(tmp_path, name, rows, header=HEADER):
    f = tmp_path / name
    f.write_text(header + "".join(rows))
    return f


def manual(conn, tmp_path, closes, name="a.csv", key=AAPL, clock=NOW, adjustment="none"):
    f = write(tmp_path, name, [bar(d, c) for d, c in zip(JUNE, closes)])
    return import_csv(conn, f, key, "own export", True, FixedClock(clock), adjustment=adjustment)


def actions(conn, tmp_path, rows, key=AAPL, cover=("2025-06-01", "2025-06-30"), name="acts.csv"):
    f = write(tmp_path, name, rows, header=ACTIONS)
    return import_actions(conn, f, key, "own records", True, date.fromisoformat(cover[0]),
                          date.fromisoformat(cover[1]), FixedClock(NOW))


def entry(manifest, asset_id, provider):
    return next(s for s in manifest["series"] if s["asset_id"] == asset_id and s["provider"] == provider)


def forecast(conn, ref, end, direction, invalidation=None):
    from market_intelligence.forecasts.store import insert_forecast
    obs = conn.execute("SELECT id, close FROM observations WHERE asset_id=? AND session_date=?",
                       (AAPL.asset_id, ref)).fetchone()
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


# --- adjustment basis -------------------------------------------------------------------

def test_import_requires_an_adjustment_declaration(repo, conn, tmp_path):
    add(repo, AAPL)
    f = write(tmp_path, "a.csv", [bar(d, 100) for d in JUNE[:3]])
    with pytest.raises(ImportRefused, match="--adjustment"):
        import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW))
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0
    assert import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="none").inserted == 3


def test_file_adjustment_column_must_agree_with_the_declaration(repo, conn, tmp_path):
    add(repo, AAPL)
    f = write(tmp_path, "a.csv", [bar(d, 100, adj="split") for d in JUNE[:2]],
              header="date,open,high,low,close,volume,adjustment\n")
    with pytest.raises(ImportRefused, match="adjustment"):
        import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    assert import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW)).inserted == 2  # column declares it


def test_adjusted_and_unadjusted_prices_never_mix_in_one_series(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 102])
    later = write(tmp_path, "b.csv", [bar(d, 50) for d in JUNE[3:5]])
    with pytest.raises(ImportRefused, match="never mixed"):
        import_csv(conn, later, AAPL, "own export", True, FixedClock(NOW), adjustment="split")
    # The same guard protects every ingest path, not just the CSV command.
    mixed = write(tmp_path, "c.csv", [bar(d, 50, adj="split") for d in JUNE[3:5]],
                  header="date,open,high,low,close,volume,adjustment\n")
    rep = ingest(conn, ManualCsvProvider(mixed, AAPL, "own export"), [AAPL], FixedClock(NOW),
                 start=date(2025, 1, 1))
    assert (rep.inserted, rep.rejected) == (0, 2)
    reasons = [r[0] for r in conn.execute("SELECT reason FROM ingest_rejections")]
    assert all("never mixed" in r for r in reasons)
    assert {r[0] for r in conn.execute("SELECT DISTINCT adjustment FROM observations")} == {"none"}


# --- idempotence, duplicates, interruption, corrections ---------------------------------

def test_reimporting_the_same_file_is_idempotent(repo, conn, tmp_path):
    add(repo, AAPL)
    first = manual(conn, tmp_path, [100, 101, 102])
    digest = build_manifest(conn, NOW)["digest"]
    again = manual(conn, tmp_path, [100, 101, 102])
    assert (first.inserted, again.inserted, again.duplicates, again.corrected) == (3, 0, 3, 0)
    assert build_manifest(conn, NOW)["digest"] == digest


def test_conflicting_duplicate_rows_in_one_file_are_rejected(repo, conn, tmp_path):
    add(repo, AAPL)
    f = write(tmp_path, "a.csv", [bar(JUNE[0], 100), bar(JUNE[0], 105), bar(JUNE[1], 101)])
    rep = import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    assert (rep.inserted, rep.rejected) == (1, 2)
    assert [str(b.session_date) for b in load_series(conn, AAPL.asset_id, "manual")] == [JUNE[1]]
    q = quality_report(conn, NOW)[0]
    assert q["duplicate_rejections"] == 2


def test_interrupted_import_leaves_no_partial_rows_and_marks_the_run_failed(repo, conn, tmp_path, monkeypatch):
    import market_intelligence.data.ingest as ing
    add(repo, AAPL)
    real, calls = ing._store, []

    def flaky(*a):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("disk went away")
        return real(*a)

    monkeypatch.setattr(ing, "_store", flaky)
    with pytest.raises(RuntimeError):
        manual(conn, tmp_path, [100, 101, 102])
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 0
    run = conn.execute("SELECT status, error, rows_inserted FROM ingest_runs").fetchone()
    assert run["status"] == "failed" and "interrupted" in run["error"] and run["rows_inserted"] == 0
    monkeypatch.setattr(ing, "_store", real)
    assert manual(conn, tmp_path, [100, 101, 102]).inserted == 3


def test_late_correction_is_recorded_and_never_overwrites(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 102])
    fix = write(tmp_path, "fix.csv", [bar(JUNE[1], 101.5)])
    rep = import_csv(conn, fix, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    assert (rep.inserted, rep.rejected, rep.corrected) == (0, 0, 1)
    assert [b.close for b in load_series(conn, AAPL.asset_id, "manual")] == [100, 101, 102]
    c = conn.execute("SELECT * FROM observation_corrections").fetchone()
    orig = conn.execute("SELECT id FROM observations WHERE session_date=?", (JUNE[1],)).fetchone()[0]
    assert (c["observation_id"], c["close"], c["session_date"]) == (orig, 101.5, JUNE[1])
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE observation_corrections SET close = 1")
    again = import_csv(conn, fix, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    assert (again.corrected, again.duplicates) == (0, 1)
    q = quality_report(conn, NOW)[0]
    assert q["corrections"] == [{"session_date": JUNE[1], "stored_close": 101, "corrected_close": 101.5}]
    assert entry(build_manifest(conn, NOW), AAPL.asset_id, "manual")["corrections"] == 1


def test_bars_from_another_provider_are_separate_series_not_corrections(repo, conn, tmp_path):
    add(repo, AAPL)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW), start=date(2025, 6, 1))
    manual(conn, tmp_path, [100, 101, 102])
    assert conn.execute("SELECT count(*) FROM observation_corrections").fetchone()[0] == 0
    fixture_close = load_series(conn, AAPL.asset_id, "fixture")[0].close
    assert fixture_close != 100 and load_series(conn, AAPL.asset_id, "manual")[0].close == 100
    m = build_manifest(conn, NOW)
    fx, mn = entry(m, AAPL.asset_id, "fixture"), entry(m, AAPL.asset_id, "manual")
    assert fx["data_status"] == "synthetic" and mn["data_status"] == "historical"
    assert fx["content_digest"] != mn["content_digest"]


# --- quality report and corporate actions -------------------------------------------------

def test_outlier_and_possible_unrecorded_split_are_reported_until_explained(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 50.5, 51, 52])
    q = quality_report(conn, NOW)[0]
    assert JUNE[2] in q["suspicious"]["outlier_return"]
    assert q["suspicious"]["possible_corporate_action"] == [{"session_date": JUNE[2], "ratio": 2.0}]
    actions(conn, tmp_path, [f"{JUNE[2]},split,2,,,,2-for-1\n"])
    assert quality_report(conn, NOW)[0]["suspicious"]["possible_corporate_action"] == []


def test_repeated_bars_and_gaps_are_reported_not_filled(repo, conn, tmp_path):
    add(repo, AAPL)
    f = write(tmp_path, "a.csv", [bar(JUNE[0], 100), bar(JUNE[1], 100), bar(JUNE[3], 101)])
    import_csv(conn, f, AAPL, "own export", True, FixedClock(NOW), adjustment="none")
    q = quality_report(conn, NOW)[0]
    assert q["gaps"] == {"count": 1, "dates": [JUNE[2]]}
    assert q["stale"]["repeated_bars"] == [JUNE[1]]
    assert len(load_series(conn, AAPL.asset_id, "manual")) == 3  # nothing filled in


def test_split_adjusted_series_is_derived_and_observations_are_untouched(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 50.5, 51, 52])
    actions(conn, tmp_path, [f"{JUNE[2]},split,2,,,,2-for-1\n"])
    bars, info = adjusted_series(conn, AAPL, "manual")
    assert [b.close for b in bars] == [50, 50.5, 50.5, 51, 52]
    assert [b.volume for b in bars][:2] == [2000, 2000]
    assert [b.close for b in load_series(conn, AAPL.asset_id, "manual")] == [100, 101, 50.5, 51, 52]
    assert info["basis"] == "none" and len(info["applied"]) == 1 and info["restarted_at"] is None
    assert adjusted_series(conn, AAPL, "manual")[1]["version"] == info["version"]
    # As of a date before the ex-date, the split is not applied (no look-ahead).
    early = datetime(2025, 6, 3, 21, 0, tzinfo=timezone.utc)
    assert [b.close for b in adjusted_series(conn, AAPL, "manual", early)[0]] == [100, 101]


def test_action_without_a_price_factor_restarts_the_derived_series(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 90, 91, 92])
    actions(conn, tmp_path, [f"{JUNE[2]},spin_off,,,,,SpinCo distributed\n"])
    bars, info = adjusted_series(conn, AAPL, "manual")
    assert [str(b.session_date) for b in bars] == JUNE[2:5]
    assert info["restarted_at"] == JUNE[2]


def test_outcome_across_a_recorded_split_uses_the_ratio(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 50.5, 51, 52])
    actions(conn, tmp_path, [f"{JUNE[2]},split,2,,,,2-for-1\n"])
    forecast(conn, JUNE[1], JUNE[3], "up", invalidation=[{"type": "close_below", "level": 95}])
    assert resolve_due(conn, NOW).resolved == 1
    o = conn.execute("SELECT * FROM forecast_outcomes").fetchone()
    assert o["realized_return"] == pytest.approx(51 / 50.5 - 1)
    assert (o["realized_direction"], o["is_correct"]) == ("up", 1)
    assert "split" in o["note"]


def test_outcome_spanning_an_action_without_a_price_factor_is_void(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 90, 91, 92])
    actions(conn, tmp_path, [f"{JUNE[2]},spin_off,,,,,SpinCo distributed\n"])
    forecast(conn, JUNE[1], JUNE[3], "down")
    rep = resolve_due(conn, NOW)
    o = conn.execute("SELECT status, is_correct, note FROM forecast_outcomes").fetchone()
    assert (rep.void, o["status"], o["is_correct"]) == (1, "void", None)
    assert "spin_off" in o["note"]


def test_corporate_actions_need_permission_and_coverage_and_are_append_only(repo, conn, tmp_path):
    add(repo, AAPL, BTC)
    f = write(tmp_path, "acts.csv", [f"{JUNE[2]},split,2,,,,2-for-1\n"], header=ACTIONS)
    cover = (date(2025, 6, 1), date(2025, 6, 30))
    with pytest.raises(ImportRefused) as exc:
        import_actions(conn, f, AAPL, "own records", False, *cover, FixedClock(NOW))
    assert exc.value.code == 3
    with pytest.raises(ImportRefused, match="outside"):
        import_actions(conn, f, AAPL, "own records", True, date(2025, 7, 1), date(2025, 7, 31), FixedClock(NOW))
    with pytest.raises(ImportRefused, match="stocks"):
        import_actions(conn, f, BTC, "own records", True, *cover, FixedClock(NOW))
    with pytest.raises(ImportRefused, match="ratio"):
        actions(conn, tmp_path, [f"{JUNE[2]},split,,,,,missing ratio\n"], name="bad.csv")
    assert import_actions(conn, f, AAPL, "own records", True, *cover, FixedClock(NOW))["inserted"] == 1
    assert import_actions(conn, f, AAPL, "own records", True, *cover, FixedClock(NOW))["inserted"] == 0
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE corporate_actions SET ratio = 3")


def test_corrected_action_supersedes_without_deleting(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 50.5, 51, 52])
    actions(conn, tmp_path, [f"{JUNE[2]},split,3,,,,typo\n"])
    rep = actions(conn, tmp_path, [f"{JUNE[2]},split,2,,,,2-for-1\n"], name="fixed.csv")
    assert rep["corrected"] == 1
    assert conn.execute("SELECT count(*) FROM corporate_actions").fetchone()[0] == 2
    assert [b.close for b in adjusted_series(conn, AAPL, "manual")[0]][:2] == [50, 50.5]


# --- manifest ---------------------------------------------------------------------------

def test_manifest_digest_is_reproducible_across_isolated_data_dirs(tmp_path):
    def build(name, closes, clock):
        c = connect(tmp_path / f"{name}.db")
        migrate_database(c)
        add(AssetRepository(c, max_assets=50), AAPL)
        d = tmp_path / name
        d.mkdir()
        manual(c, d, closes, clock=clock)
        m = build_manifest(c, clock)
        c.close()
        return m

    one = build("one", [100, 101, 102], NOW)
    two = build("two", [100, 101, 102], NOW + timedelta(days=1))
    other = build("three", [100, 101, 102.5], NOW)
    assert one["digest"] == two["digest"] != other["digest"]
    assert one["generated_at"] != two["generated_at"]


def test_manifest_separates_synthetic_historical_and_unavailable(repo, conn, tmp_path):
    add(repo, AAPL, MSFT, BTC)
    ingest(conn, FixtureProvider(), [MSFT], FixedClock(NOW), start=date(2025, 6, 1))
    manual(conn, tmp_path, [100, 101, 102])
    m = build_manifest(conn, NOW)
    assert m["summary"] == {"synthetic": 1, "historical": 1, "delayed": 0, "live": 0, "unavailable": 1}
    assert m["unavailable"] == [{"asset_id": BTC.asset_id, "reason": "no stored observations"}]
    fx, mn = entry(m, MSFT.asset_id, "fixture"), entry(m, AAPL.asset_id, "manual")
    assert not fx["eligibility"]["validated_evaluation"]
    assert any("synthetic" in b for b in fx["eligibility"]["blockers"])
    assert any("corporate-action" in b for b in mn["eligibility"]["blockers"])
    actions(conn, tmp_path, [])  # an empty file: "no actions in June 2025", stated by the user
    mn = entry(build_manifest(conn, NOW), AAPL.asset_id, "manual")
    assert mn["eligibility"] == {"validated_evaluation": True, "blockers": []}


def test_manifest_records_provenance_timestamps_and_availability(repo, conn, tmp_path):
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 102])
    e = entry(build_manifest(conn, NOW), AAPL.asset_id, "manual")
    sha = hashlib.sha256((tmp_path / "a.csv").read_bytes()).hexdigest()
    assert [s["sha256"] for s in e["source_files"]] == [sha]
    assert e["source"] == "own export" and e["adjustment"] == "none"
    assert e["coverage"]["first"] == JUNE[0] and e["coverage"]["bars"] == 3
    assert e["observed_at"]["first"] == "2025-06-02T20:00:00+00:00"  # 16:00 New York (EDT)
    assert e["ingested_at"]["first"] == NOW.isoformat()
    assert e["calendar_versions"] and e["identity"]["quote_currency"] == "USD"
    assert e["point_in_time"]["suitable"] is False
    assert "revision history" in e["point_in_time"]["reason"]


def test_bars_captured_promptly_are_labelled_point_in_time(repo, conn, tmp_path):
    add(repo, AAPL)
    f = write(tmp_path, "a.csv", [bar("2025-06-27", 100)])
    import_csv(conn, f, AAPL, "own export", True,
               FixedClock(datetime(2025, 6, 27, 22, 0, tzinfo=timezone.utc)), adjustment="none")
    e = entry(build_manifest(conn, NOW), AAPL.asset_id, "manual")
    assert e["point_in_time"]["suitable"] is True


# --- evaluation gate --------------------------------------------------------------------

def test_validated_evaluation_is_blocked_on_synthetic_data(repo, conn):
    from market_intelligence.evaluation.harness import run_evaluation
    add(repo, AAPL)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW), start=date(2025, 5, 1))
    with pytest.raises(DatasetBlocked, match="synthetic"):
        run_evaluation(conn, "stock", 1, NOW, validated=True)
    res = run_evaluation(conn, "stock", 1, NOW)
    man = json.loads(conn.execute("SELECT manifest_json FROM evaluation_runs WHERE run_id=?",
                                  (res.run_id,)).fetchone()[0])
    assert man["dataset"]["validated"] is False and man["dataset"]["excluded"] == []
    assert "synthetic" in man["note"]
    assert man["data_version"] == build_manifest(conn, NOW, [AAPL.asset_id])["digest"]


def test_cli_manifest_quality_and_actions(tmp_path, capsys):
    from market_intelligence.cli import main
    d = str(tmp_path / "cli")
    assert main(["--data-dir", d, "asset", "add", "stock", "XNAS", "AAPL", "USD", "--approve"]) == 0
    f = write(tmp_path, "a.csv", [bar(x, 100 + i) for i, x in enumerate(JUNE[:3])])
    base = ["--data-dir", d, "data", "import-csv", str(f), "--asset", AAPL.asset_id,
            "--source", "own export", "--permitted"]
    assert main(base) == 7
    assert main(base + ["--adjustment", "none"]) == 0
    acts = write(tmp_path, "acts.csv", [], header=ACTIONS)
    assert main(["--data-dir", d, "data", "import-actions", str(acts), "--asset", AAPL.asset_id,
                 "--source", "own records", "--permitted", "--covers-from", "2025-06-01",
                 "--covers-to", "2025-06-30"]) == 0
    out = tmp_path / "manifest.json"
    assert main(["--data-dir", d, "data", "manifest", "--out", str(out)]) == 0
    m = json.loads(out.read_text())
    assert m["series"][0]["eligibility"]["validated_evaluation"] is True
    capsys.readouterr()
    assert main(["--data-dir", d, "--json", "data", "quality"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["asset_id"] == AAPL.asset_id


def test_void_outcomes_are_counted_in_the_service_summary(repo, conn, tmp_path):
    from market_intelligence.config import Config
    from market_intelligence.service.scheduler import Service
    add(repo, AAPL)
    manual(conn, tmp_path, [100, 101, 90, 91, 92])
    actions(conn, tmp_path, [f"{JUNE[2]},spin_off,,,,,SpinCo distributed\n"])
    forecast(conn, JUNE[1], JUNE[3], "down")
    summary = Service(conn, Config.defaults(), FixedClock(NOW))._job_outcomes(NOW)
    assert "1 void" in summary
