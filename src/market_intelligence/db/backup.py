"""Consistent backups and verified restores of the local database.

Backup uses SQLite's online backup API, so the snapshot is consistent even in WAL
mode while the service is writing. Each backup gets a JSON manifest (sha256, schema
versions, row counts).

Restore is verified *before* anything is overwritten:
1. sha256 matches the manifest (when one is present);
2. `PRAGMA integrity_check` is "ok";
3. migration checksums match this checkout (no edited or newer-than-code schema);
4. the background service is not running (its lock is free);
5. the current database is backed up first (`pre-restore-*`), so restore is reversible.
The copy itself goes through the backup API into the live file, which replaces the
destination in a single operation.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from ..errors import ApprovalRequired, MigrationError
from .connection import connect
from .migrate import MigrationRunner

COUNT_TABLES = ("assets", "observations", "forecasts", "forecast_outcomes", "alerts", "sim_positions")


class BackupError(MigrationError):
    """A backup could not be created or failed verification."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(conn: sqlite3.Connection) -> dict:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in COUNT_TABLES if t in names}


def _check(path: Path) -> dict:
    """Open read-only, run integrity + migration verification, return facts."""
    if not path.is_file():
        raise BackupError(f"backup not found: {path}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise BackupError(f"cannot open {path}: {exc}") from exc
    try:
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise BackupError(f"{path.name} is not a valid SQLite database: {exc}") from exc
        if result != "ok":
            raise BackupError(f"integrity check failed for {path.name}: {result}")
        runner = MigrationRunner(conn)
        runner.verify()  # raises on edited or unknown (newer) migrations
        status = runner.status()
        return {"integrity": "ok", "migrations": [s.version for s in status if s.state == "applied"],
                "pending": [s.version for s in status if s.state == "pending"], "counts": _counts(conn)}
    finally:
        conn.close()


def create_backup(db_file: Path, dest_dir: Path, now: datetime, label: str = "backup") -> dict:
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    dest = dest_dir / f"{label}-{stamp}.db"
    n = 1
    while dest.exists():
        n += 1
        dest = dest_dir / f"{label}-{stamp}-{n}.db"
    src = connect(db_file)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    facts = _check(dest)
    manifest = {"file": dest.name, "created_at": now.isoformat(), "sha256": _sha256(dest),
                "bytes": dest.stat().st_size, **facts,
                "note": "local backup of research/simulation data; contains no credentials"}
    dest.with_suffix(".json").write_text(json.dumps(manifest, indent=2))
    return {"path": str(dest), **manifest}


def verify_backup(path: Path) -> dict:
    facts = _check(path)
    manifest_file = path.with_suffix(".json")
    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text())
        if manifest.get("sha256") != _sha256(path):
            raise BackupError(f"{path.name} does not match its manifest checksum (modified or corrupt)")
        facts["manifest"] = "checksum ok"
    else:
        facts["manifest"] = "absent (integrity and schema verified only)"
    return facts


def restore_backup(db_file: Path, backup: Path, backup_dir: Path, now: datetime, approve: bool,
                   service_running: bool) -> dict:
    if approve is not True:
        raise ApprovalRequired("restoring replaces the current database; re-run with --approve")
    if service_running:
        raise BackupError("the background service is running; stop it before restoring")
    facts = verify_backup(backup)
    safety = create_backup(db_file, backup_dir, now, label="pre-restore") if db_file.exists() else None
    src = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    try:
        dst = connect(db_file)
        try:
            src.backup(dst)
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            MigrationRunner(dst).migrate()  # bring an older backup up to the current schema
            restored = _counts(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return {"restored_from": str(backup), "safety_backup": safety["path"] if safety else None,
            "verified": facts, "counts": restored}
