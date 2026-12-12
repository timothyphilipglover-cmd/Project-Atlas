"""SQLite connection helpers and migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .connection import connect
from .migrate import MIGRATIONS_DIR, MigrationRunner

__all__ = ["connect", "migrate_database", "MIGRATIONS_DIR", "MigrationRunner"]


def migrate_database(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    return MigrationRunner(conn, migrations_dir).migrate()
