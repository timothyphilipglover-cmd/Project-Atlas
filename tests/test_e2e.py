"""End-to-end: fixture ingestion → screening → forecast → persistence → simulated alert
event → outcome evaluation → dashboard, plus immutability, leakage and backup/restore.

All data is synthetic fixture data; nothing here is evidence of predictive skill.
"""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from market_intelligence.alerts.engine import AlertConfig, evaluate as evaluate_alerts
from market_intelligence.clock import FixedClock
from market_intelligence.config import Config
from market_intelligence.data.ingest import ingest
from market_intelligence.db import connect, migrate_database
from market_intelligence.db.backup import BackupError, create_backup, restore_backup, verify_backup
from market_intelligence.errors import ApprovalRequired, MigrationError
from market_intelligence.evaluation.harness import run_evaluation
from market_intelligence.evaluation.outcomes import resolve_due
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.forecasts.store import insert_forecast, latest_forecasts
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetRepository, AssetSpec
from market_intelligence.ui.server import Dashboard

T0 = datetime(2025, 6, 20, 23, 0, tzinfo=timezone.utc)   # Friday, after US close
T1 = datetime(2025, 7, 10, 23, 0, tzinfo=timezone.utc)   # later: outcomes are due
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
BTC = AssetKey.parse("crypto", "COINBASE", "BTC", "USD")
MSFT = AssetKey.parse("stock", "XNAS", "MSFT", "USD")
KEYS = [AAPL, MSFT, BTC]


class Notifier:
    def __init__(self):
        self.sent = []

    def send(self, title, body):
        self.sent.append((title, body))


def build(conn, now=T0):
    repo = AssetRepository(conn, max_assets=50)
    for k in KEYS:
        repo.add(AssetSpec(k.asset_class, k.venue, k.symbol, k.quote_currency), approve=True)
    ingest(conn, FixtureProvider(), KEYS, FixedClock(now), sleep=lambda s: None)


def simulated_strong(conn, base):
    """A STRONG_BUY research record standing in for a validated gate (fixture models are
    never promoted automatically, so the alert path is exercised with a simulated event)."""
    rec = {k: base[k] for k in base.keys()}
    for col in [c for c in rec if c.endswith("_json")]:
        rec[col] = json.loads(rec[col]) if isinstance(rec[col], str) and rec[col] else rec[col]
    # This is an isolated test-only transformation of the simulated record, not
    # real market provenance. Production ingestion never performs this conversion.
    rec["is_synthetic"] = 0
    rec["provenance_json"].update(synthetic=False, data_status="historical", test_only=True)
    rec["data_quality_json"].update(
        freshness="current", data_status="historical", analysis_eligible=True, test_only=True)
    later = "2025-06-21T00:00:00+00:00"  # a later gate decision, before the next bar
    rec.update(as_of=later, created_at=later, model_id="simulated-gate", model_version="e2e",
               research_state="STRONG_BUY", decision_state="STRONG_BUY",
               predicted_direction="up", probability_up=0.71, probability_status="calibrated",
               state_reason="simulated validated gate (test only)")
    from market_intelligence.forecasts.store import forecast_id

    rec["forecast_id"] = forecast_id(rec["asset_id"], rec["horizon"], rec["as_of"], "simulated-gate", "e2e")
    rec.pop("strong_sell_kind", None)
    insert_forecast(conn, rec)
    return rec["forecast_id"]


def test_full_research_flow(conn, tmp_path):
    # 1. fixture ingestion up to T0 only
    build(conn, T0)
    latest = conn.execute("SELECT max(observed_at) FROM observations").fetchone()[0]
    assert latest <= T0.isoformat()
    # 2–4. screening + forecasts + persistence
    rep = analyze(conn, KEYS, T0, AnalysisSettings())
    assert rep.created == 15  # 3 assets × horizons 1–5, separate records
    rows = latest_forecasts(conn, limit=100)
    assert {(f["asset_id"], f["horizon"]) for f in rows} == {(k.asset_id, h) for k in KEYS for h in range(1, 6)}
    for f in rows:
        assert f["is_synthetic"] == 1
        # no validated model on fixture data → no fabricated confidence or STRONG labels
        assert not f["research_state"].startswith("STRONG")
        if f["probability_status"] != "calibrated":
            assert f["probability_up"] is None
    again = analyze(conn, KEYS, T0, AnalysisSettings())
    assert again.created == 0 and again.existing == 15  # reproducible, idempotent as-of records

    # 5. simulated alert event (dedupe on re-evaluation)
    base = conn.execute("SELECT * FROM forecasts WHERE asset_id=? AND horizon=2", (AAPL.asset_id,)).fetchone()
    strong_id = simulated_strong(conn, base)
    n = Notifier()
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:00")
    first = evaluate_alerts(conn, cfg, n, T0)
    second = evaluate_alerts(conn, cfg, n, T0)
    assert first["queued"] == 1 and len(n.sent) == 1
    assert second["queued"] == 0 and len(n.sent) == 1
    assert "Research / simulation only" in n.sent[0][1]

    # immutability of predictions
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("UPDATE forecasts SET research_state='HOLD' WHERE forecast_id=?", (strong_id,))
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("DELETE FROM forecasts WHERE forecast_id=?", (strong_id,))

    # 6. later data arrives; outcomes resolve on exact endpoints and are immutable
    ingest(conn, FixtureProvider(), KEYS, FixedClock(T1), sleep=lambda s: None)
    out = resolve_due(conn, T1)
    # Fifteen synthetic analyses are not scored; the explicit test-only historical
    # simulated forecast follows the normal endpoint-scoring path.
    assert out.resolved + out.missing + out.invalidated + out.abstained == 16 and not out.errors
    assert out.resolved == 1 and out.abstained == 15
    oid = conn.execute("SELECT forecast_id FROM forecast_outcomes LIMIT 1").fetchone()[0]
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("UPDATE forecast_outcomes SET status='missing' WHERE forecast_id=?", (oid,))
    assert resolve_due(conn, T1).resolved == 0  # never re-scored

    # baseline comparison + sample-size handling in the evaluation harness
    ev = run_evaluation(conn, "stock", 1, T1)
    assert ev.status == "ok", ev.note
    assert any(k.startswith("persistence_vs_") for k in ev.comparisons)
    assert conn.execute("SELECT count(*) FROM model_registry WHERE status='active'").fetchone()[0] == 0

    # 7. dashboard renders the stored results honestly
    data_dir = tmp_path / "dash"
    data_dir.mkdir()
    from market_intelligence.paths import db_path

    conn.execute(f"VACUUM INTO '{db_path(data_dir)}'")
    dash = Dashboard(data_dir, Config.defaults(), FixedClock(T1))
    c2 = dash.conn()
    try:
        acc = dash.accuracy(c2)
        assert "SPARSE" in acc  # few resolved live outcomes must be flagged, not interpreted
        assert "simulated-gate" in acc
        detail = dash.asset(c2, AAPL.asset_id)
        assert "STRONG_BUY" in detail and "SYNTHETIC" in detail.upper()
        assert "calibrated" in detail or "not calibrated" in detail
    finally:
        c2.close()


def test_no_lookahead_features_identical_with_future_data(tmp_path):
    """Leakage guard: a forecast made as-of T0 is byte-identical whether or not later
    observations already exist in the database."""
    a, b = connect(tmp_path / "a.db"), connect(tmp_path / "b.db")
    for c in (a, b):
        migrate_database(c)
    build(a, T0)
    build(b, T1)  # b already holds data after T0
    analyze(a, KEYS, T0, AnalysisSettings())
    analyze(b, KEYS, T0, AnalysisSettings())
    cols = ("forecast_id, reference_session, reference_price, features_json, regime_json,"
            " predicted_direction, probability_up, research_state, data_quality_json")
    ra = a.execute(f"SELECT {cols} FROM forecasts ORDER BY forecast_id").fetchall()
    rb = b.execute(f"SELECT {cols} FROM forecasts ORDER BY forecast_id").fetchall()
    assert [tuple(r) for r in ra] == [tuple(r) for r in rb]


def test_backup_verify_restore_roundtrip(conn, db_path, tmp_path):
    build(conn, T0)
    analyze(conn, KEYS, T0, AnalysisSettings())
    before = conn.execute("SELECT count(*) FROM forecasts").fetchone()[0]
    bdir = tmp_path / "backups"
    b = create_backup(db_path, bdir, T0)
    assert b["integrity"] == "ok" and b["counts"]["forecasts"] == before
    assert verify_backup(__import__("pathlib").Path(b["path"]))["manifest"] == "checksum ok"

    # damage the live DB after the backup (new data + removed asset)
    ingest(conn, FixtureProvider(), KEYS, FixedClock(T1), sleep=lambda s: None)
    analyze(conn, KEYS, T1, AnalysisSettings())
    assert conn.execute("SELECT count(*) FROM forecasts").fetchone()[0] > before
    conn.close()

    with pytest.raises(ApprovalRequired):
        restore_backup(db_path, __import__("pathlib").Path(b["path"]), bdir, T1, approve=False,
                       service_running=False)
    with pytest.raises(BackupError, match="service is running"):
        restore_backup(db_path, __import__("pathlib").Path(b["path"]), bdir, T1, approve=True,
                       service_running=True)
    res = restore_backup(db_path, __import__("pathlib").Path(b["path"]), bdir, T1, approve=True,
                         service_running=False)
    assert res["counts"]["forecasts"] == before and res["safety_backup"]
    c = connect(db_path)
    assert c.execute("SELECT count(*) FROM forecasts").fetchone()[0] == before
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()
    # the pre-restore safety copy holds the newer state, so the restore is reversible
    safety = connect(res["safety_backup"])
    assert safety.execute("SELECT count(*) FROM forecasts").fetchone()[0] > before
    safety.close()


def test_restore_rejects_tampered_or_foreign_backups(conn, db_path, tmp_path):
    from pathlib import Path

    build(conn, T0)
    b = Path(create_backup(db_path, tmp_path / "bk", T0)["path"])
    # 1. bytes changed after the manifest was written
    data = bytearray(b.read_bytes())
    data[-10] ^= 0xFF
    b.write_bytes(bytes(data))
    with pytest.raises(BackupError):
        verify_backup(b)
    # 2. not a database
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"hello, not sqlite" * 100)
    with pytest.raises(BackupError):
        verify_backup(junk)
    # 3. a backup with a schema newer than this code
    newer = tmp_path / "newer.db"
    c = connect(newer)
    migrate_database(c)
    c.execute("INSERT INTO schema_migrations (version, name, checksum, applied_at) VALUES"
              " ('9999','future','x','2030-01-01T00:00:00+00:00')")
    c.close()
    with pytest.raises(MigrationError):
        verify_backup(newer)
    # the live database is untouched by every rejected attempt
    assert connect(db_path).execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_cli_backup_and_restore_respect_service_lock(tmp_path, capsys):
    from market_intelligence.cli import main
    from market_intelligence.service.health import ServiceLock

    d = tmp_path / "data"
    assert main(["--data-dir", str(d), "fixtures", "load", "--approve"]) == 0
    assert main(["--data-dir", str(d), "db", "backup"]) == 0
    assert "backup written" in capsys.readouterr().out
    backups = sorted((d / "backups").glob("backup-*.db"))
    assert len(backups) == 1
    assert main(["--data-dir", str(d), "db", "verify", str(backups[0])]) == 0
    assert main(["--data-dir", str(d), "db", "restore", str(backups[0])]) == 3  # no --approve
    lock = ServiceLock(d / "service.lock").acquire()
    try:
        assert main(["--data-dir", str(d), "db", "restore", str(backups[0]), "--approve"]) == 12
    finally:
        lock.release()
    assert main(["--data-dir", str(d), "db", "restore", str(backups[0]), "--approve"]) == 0
    assert "previous database saved as" in capsys.readouterr().out
