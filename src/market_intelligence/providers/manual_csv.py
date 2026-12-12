"""Manual import of user-provided daily OHLCV CSV files.

The user states where the data came from and confirms they are permitted to
store it; both are recorded as provenance on the ingest run. Rows go through
the same validation as any provider. Expected header:
    date,open,high,low,close,volume[,adjustment]
"""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path

from ..registry import AssetKey
from .base import ProviderError, ProviderInfo

MAX_ROWS = 20_000


class ManualCsvProvider:
    name = "manual"

    def __init__(self, path: Path, key: AssetKey, source_label: str, content: str | None = None,
                 adjustment: str = "none"):
        self.path = Path(path)
        self.key = key
        self.source_label = source_label
        # When given, `content` is the already-read file text (so the provenance hash
        # and the parsed rows come from the same bytes); otherwise the file is read here.
        self.content = content
        # Basis for rows without an `adjustment` column value. `import_csv` always passes
        # the user's declaration; the default only serves direct provider use in tests.
        self.adjustment = adjustment

    def info(self) -> ProviderInfo:
        return ProviderInfo("manual", "active", "historical", False,
                            f"user-provided file {self.path.name} ({self.source_label})")

    def supports(self, key: AssetKey) -> bool:
        return key == self.key

    def metadata(self, key: AssetKey) -> dict:
        return {"provider": "manual", "file": self.path.name, "source": self.source_label}

    def history(self, key: AssetKey, start: date, end: date) -> list[dict]:
        if key != self.key:
            raise ProviderError("file was imported for a different asset")
        rows = []
        # utf-8-sig: spreadsheet "CSV UTF-8" exports start with a byte-order mark.
        text = self.content if self.content is not None else self.path.read_text(encoding="utf-8-sig")
        text = text.removeprefix("\ufeff")
        reader = csv.DictReader(line for line in io.StringIO(text, newline="")
                                if not line.lstrip().startswith("#"))
        required = {"date", "open", "high", "low", "close", "volume"}
        if not reader.fieldnames or not required <= {f.strip().lower() for f in reader.fieldnames}:
            raise ProviderError(f"CSV must have columns {sorted(required)}")
        for i, raw in enumerate(reader):
            if i >= MAX_ROWS:
                raise ProviderError(f"file exceeds {MAX_ROWS} rows")
            row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            d = row.get("date", "")
            if start.isoformat() <= d[:10] <= end.isoformat() or not _looks_like_date(d):
                rows.append({
                    "session_date": d, "open": row.get("open"), "high": row.get("high"),
                    "low": row.get("low"), "close": row.get("close"),
                    "volume": row.get("volume"), "currency": key.quote_currency,
                    "adjustment": row.get("adjustment") or self.adjustment,
                })
        return rows

    def latest(self, key: AssetKey, as_of: date) -> dict | None:
        rows = self.history(key, date(1900, 1, 1), as_of)
        return rows[-1] if rows else None


def _looks_like_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False
