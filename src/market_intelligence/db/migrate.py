"""Ordered, checksummed SQL migrations.

Files are named NNNN_description.sql. Each applied file's SHA-256 is recorded;
editing an applied migration is reported as an error rather than silently
accepted. Each migration runs in its own transaction.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..errors import MigrationError

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")

_BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


@dataclass(frozen=True)
class MigrationFile:
    version: str
    name: str
    path: Path
    checksum: str
    sql: str


@dataclass(frozen=True)
class MigrationStatus:
    version: str
    name: str
    state: str  # applied | pending | modified | missing
    applied_at: str | None


class MigrationRunner:
    def __init__(self, conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR):
        self.conn = conn
        self.migrations_dir = Path(migrations_dir)
        self.conn.execute(_BOOTSTRAP)

    def files(self) -> list[MigrationFile]:
        found = []
        for path in sorted(self.migrations_dir.glob("*.sql")):
            m = _NAME.match(path.name)
            if not m:
                raise MigrationError(f"bad migration filename: {path.name}")
            data = path.read_bytes()
            found.append(
                MigrationFile(m.group(1), m.group(2), path, hashlib.sha256(data).hexdigest(),
                              data.decode("utf-8"))
            )
        versions = [f.version for f in found]
        if len(versions) != len(set(versions)):
            raise MigrationError("duplicate migration version numbers")
        return found

    def _applied(self) -> dict[str, sqlite3.Row]:
        rows = self.conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
        return {r["version"]: r for r in rows}

    def status(self) -> list[MigrationStatus]:
        applied = self._applied()
        files = {f.version: f for f in self.files()}
        out = []
        for version in sorted(set(applied) | set(files)):
            row, f = applied.get(version), files.get(version)
            if row and not f:
                out.append(MigrationStatus(version, row["name"], "missing", row["applied_at"]))
            elif f and not row:
                out.append(MigrationStatus(version, f.name, "pending", None))
            else:
                state = "applied" if row["checksum"] == f.checksum else "modified"
                out.append(MigrationStatus(version, f.name, state, row["applied_at"]))
        return out

    def verify(self) -> None:
        for s in self.status():
            if s.state == "modified":
                raise MigrationError(
                    f"migration {s.version}_{s.name} was edited after being applied; "
                    "add a new migration instead"
                )
            if s.state == "missing":
                raise MigrationError(
                    f"database has migration {s.version} that is not present in "
                    f"{self.migrations_dir} (newer database or wrong checkout?)"
                )

    def migrate(self) -> list[str]:
        self.verify()
        applied = self._applied()
        done = []
        for f in self.files():
            if f.version in applied:
                continue
            # executescript() would COMMIT an open transaction first, so the
            # BEGIN/COMMIT live inside the script itself.
            now = datetime.now(timezone.utc).isoformat()
            record = (
                "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                f"VALUES ('{f.version}', '{f.name}', '{f.checksum}', '{now}');"
            )  # values are regex/hex-validated, safe to inline
            try:
                self.conn.executescript(f"BEGIN IMMEDIATE;\n{f.sql}\n;\n{record}\nCOMMIT;")
            except sqlite3.Error as exc:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise MigrationError(f"migration {f.version}_{f.name} failed: {exc}") from exc
            done.append(f.version)
        return done
