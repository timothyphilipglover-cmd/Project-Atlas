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
                venue="VENUE", symbol=f"C{i:02d}")
    with pytest.raises(sqlite3.IntegrityError, match="watchlist_limit"):
        _insert(conn)


def test_asset_events_append_only(conn):
    _insert(conn)
    conn.execute("INSERT INTO asset_events (asset_id, event, actor, occurred_at) "
                 "VALUES ('stock:XNAS:AAPL:USD', 'added', 'test', 't')")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE asset_events SET event='removed'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM asset_events")
