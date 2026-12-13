import sqlite3

import pytest

from market_intelligence.db import MIGRATIONS_DIR, connect, migrate_database
from market_intelligence.db.migrate import MigrationRunner
from market_intelligence.errors import MigrationError

ALL = sorted(f.name[:4] for f in MIGRATIONS_DIR.glob("*.sql"))


def test_fresh_db_applies_all_in_order(db_path):
    conn = connect(db_path)
    applied = MigrationRunner(conn, MIGRATIONS_DIR).migrate()
    assert applied == ALL and ALL[:3] == ["0001", "0002", "0003"]
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    assert [r["version"] for r in rows] == ALL


def test_second_run_applies_nothing(db_path):
    conn = connect(db_path)
    assert migrate_database(conn) == ALL
    assert migrate_database(conn) == []
    conn.close()
    assert migrate_database(connect(db_path)) == []


def test_status_lists_applied_and_pending(db_path, tmp_path):
    mig = tmp_path / "migs"
    mig.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        (mig / f.name).write_text(f.read_text())
    conn = connect(db_path)
    runner = MigrationRunner(conn, mig)
    runner.migrate()
    (mig / "9999_extra.sql").write_text("CREATE TABLE extra (id INTEGER PRIMARY KEY);")
    status = {s.version: s.state for s in runner.status()}
    assert status == {**{v: "applied" for v in ALL}, "9999": "pending"}


def test_migration_checksum_mismatch(db_path, tmp_path):
    mig = tmp_path / "migs"
    mig.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        (mig / f.name).write_text(f.read_text())
    conn = connect(db_path)
    MigrationRunner(conn, mig).migrate()
    (mig / "0001_foundation.sql").write_text((mig / "0001_foundation.sql").read_text() + "\n-- edited\n")
    with pytest.raises(MigrationError, match="0001"):
        MigrationRunner(conn, mig).migrate()
    assert {s.version: s.state for s in MigrationRunner(conn, mig).status()}["0001"] == "modified"


def test_failed_migration_rolls_back(db_path, tmp_path):
    mig = tmp_path / "migs"
    mig.mkdir()
    (mig / "0001_ok.sql").write_text("CREATE TABLE a (id INTEGER PRIMARY KEY);")
    (mig / "0002_bad.sql").write_text("CREATE TABLE b (id INTEGER PRIMARY KEY);\nTHIS IS NOT SQL;")
    conn = connect(db_path)
    with pytest.raises(MigrationError, match="0002"):
        MigrationRunner(conn, mig).migrate()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "a" in tables and "b" not in tables
    assert [r[0] for r in conn.execute("SELECT version FROM schema_migrations")] == ["0001"]


def test_unknown_applied_version_is_error(db_path, tmp_path):
    conn = connect(db_path)
    migrate_database(conn)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(MigrationError, match="not present"):
        MigrationRunner(conn, empty).migrate()


def _insert(conn, **over):
    row = dict(asset_id="stock:XNAS:AAPL:USD", asset_class="stock", venue="XNAS", symbol="AAPL",
               quote_currency="USD", status="active", source="user",
               approved_at="t", created_at="t", updated_at="t")
    row.update(over)
    cols = ",".join(row)
    conn.execute(f"INSERT INTO assets ({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))


def test_schema_rejects_bad_asset_class(conn):
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, asset_class="bond", asset_id="bond:XNAS:AAPL:USD")


def test_schema_rejects_inconsistent_asset_id(conn):
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, asset_id="stock:XNAS:MSFT:USD")


def test_schema_identifier_columns_immutable(conn):
    _insert(conn)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE assets SET symbol='MSFT' WHERE asset_id='stock:XNAS:AAPL:USD'")


def test_schema_trigger_backstops_cap_at_50(conn):
    for i in range(50):
        _insert(conn, asset_id=f"crypto:VENUE:C{i:02d}:USD", asset_class="crypto",
                venue="VENUE", symbol=f"C{i:02d}", watch_group="atlas" if i >= 40 else "personal")
    # Either backstop may fire first: the combined cap of 50 or the 40 personal cap.
    with pytest.raises(sqlite3.IntegrityError, match="watchlist_limit|group_limit"):
        _insert(conn)


def test_asset_events_append_only(conn):
    _insert(conn)
    conn.execute("INSERT INTO asset_events (asset_id, event, actor, occurred_at) "
                 "VALUES ('stock:XNAS:AAPL:USD', 'added', 'test', 't')")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE asset_events SET event='removed'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM asset_events")


def _forecast_row(conn, fid, **over):
    cols = dict(forecast_id=fid, asset_id="stock:XNAS:AAPL:USD", asset_class="stock", horizon=1,
                horizon_unit="session", created_at="t", as_of=fid, convention_version="c", neutral_band=0.0,
                model_id="m", model_version="1", feature_version="f", predicted_direction="up",
                probability_status="not_calibrated", research_state="NO_ACTION", state_reason="r",
                features_json="{}", evidence_json="[]", counter_evidence_json="[]", regime_json="{}",
                data_quality_json="{}", invalidation_json="[]", provenance_json="{}", is_synthetic=1)
    cols.update(over)
    conn.execute(f"INSERT INTO forecasts ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                 tuple(cols.values()))


def test_expired_outcome_migration_keeps_rows_and_immutability(db_path, tmp_path):
    """0010 rebuilds forecast_outcomes to allow 'expired'. Existing outcomes must
    survive and the immutability triggers must come back."""
    import shutil

    mig = tmp_path / "mig"
    mig.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if f.name[:4] < "0010":
            shutil.copy(f, mig / f.name)
    conn = connect(db_path)
    MigrationRunner(conn, mig).migrate()
    _insert(conn)
    for fid in ("f1", "f2"):
        _forecast_row(conn, fid)
    conn.execute("INSERT INTO forecast_outcomes (forecast_id, status, realized_return, realized_direction,"
                 " is_correct, evaluated_at) VALUES ('f1', 'resolved', 0.01, 'up', 1, 't')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO forecast_outcomes (forecast_id, status, evaluated_at) VALUES ('f2','expired','t')")
    assert MigrationRunner(conn, MIGRATIONS_DIR).migrate()[0] == "0010"
    row = conn.execute("SELECT * FROM forecast_outcomes WHERE forecast_id='f1'").fetchone()
    assert (row["status"], row["realized_return"], row["is_correct"]) == ("resolved", 0.01, 1)
    conn.execute("INSERT INTO forecast_outcomes (forecast_id, status, evaluated_at) VALUES ('f2','expired','t')")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE forecast_outcomes SET status='missing' WHERE forecast_id='f2'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("DELETE FROM forecast_outcomes")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO forecast_outcomes (forecast_id, status, evaluated_at) VALUES ('f9','expired','t')")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_decision_state_migration_preserves_existing_forecasts(db_path, tmp_path):
    """0014 adds data eligibility without rewriting immutable historical decisions."""
    import shutil

    mig = tmp_path / "before_0014"
    mig.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if f.name[:4] < "0014":
            shutil.copy(f, mig / f.name)
    conn = connect(db_path)
    MigrationRunner(conn, mig).migrate()
    _insert(conn)
    _forecast_row(conn, "historical")
    before = dict(conn.execute("SELECT * FROM forecasts WHERE forecast_id='historical'").fetchone())

    assert MigrationRunner(conn, MIGRATIONS_DIR).migrate() == ["0014"]
    after = dict(conn.execute("SELECT * FROM forecasts WHERE forecast_id='historical'").fetchone())
    assert after["state_reason"] == before["state_reason"] == "r"
    assert after["research_state"] == before["research_state"] == "NO_ACTION"
    assert after["decision_state"] == "LEGACY"
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _forecast_row(conn, "new", decision_state="PROMOTED")
    conn.close()
