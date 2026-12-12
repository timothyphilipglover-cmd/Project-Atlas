"""Local data directory resolution."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_DATA_DIR = Path.home() / "Library" / "Application Support" / "MarketIntelligence"
DB_FILENAME = "market_intelligence.db"


def resolve_data_dir(configured: str | None, override: str | None = None) -> Path:
    """Precedence: explicit override (--data-dir) > $MI_DATA_DIR > config > default.

    The directory is created with owner-only permissions. The permissions of a
    directory that already exists are left alone (it may be a user folder).
    """
    chosen = override or os.environ.get("MI_DATA_DIR") or configured or str(DEFAULT_DATA_DIR)
    path = Path(chosen).expanduser().resolve()
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
        os.chmod(path, 0o700)  # mkdir's mode is filtered by umask
    (path / "logs").mkdir(exist_ok=True, mode=0o700)
    return path


def db_path(data_dir: Path) -> Path:
    return data_dir / DB_FILENAME
