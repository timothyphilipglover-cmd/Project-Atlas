"""Manual historical import — the supported route for real market data.

No network data source has verifiable terms (docs/providers/decision-record-2026-12-12.md),
so real history enters only as a file the user downloaded themselves and confirms they may
store. This module adds the guards around `ManualCsvProvider` + `ingest`:

* explicit permission, and refusal of sources whose terms forbid this use;
* one source per series: every manual import is stored as provider ``manual``, so a second
  origin for the same asset would silently mix two providers inside one time series;
* file provenance (name, sha256, size, rows, date range, export date) on the ingest run;
* a read-only dry run (`inspect_csv`) that shows what an import would do.

Nothing here touches the network or the watchlist.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from ..calendars import calendar_for
from ..clock import Clock
from ..errors import MarketIntelligenceError
from ..providers.base import ProviderError
from ..providers.manual_csv import ManualCsvProvider
from ..registry import AssetKey
from .ingest import IngestReport, ingest
from .store import series_basis
from .validation import ADJUSTMENTS, validate_rows

MAX_BYTES = 16 * 1024 * 1024
EARLIEST = date(1900, 1, 1)

# Sources whose terms (as reviewed) do not allow storing their data for this app.
# Matching is by whole word in the user's --source label, case-insensitive.
RESTRICTED_SOURCES = {
    "legend": "Legend publishes no market-data API and its terms prohibit bots and scraping "
              "(docs/providers/legend.md)",
    "coinbase": "Coinbase's Market Data Terms could not be verified and reportedly bar use to "
                "benchmark or improve models without written consent "
                "(docs/providers/decision-record-2026-12-12.md)",
}


class ImportRefused(MarketIntelligenceError):
    """The import was refused before anything was stored. `code` is the CLI exit code."""

    def __init__(self, message: str, code: int = 7):
        super().__init__(message)
        self.code = code


def _read(path: Path) -> tuple[str, dict]:
    path = Path(path)
    try:
        size = path.stat().st_size
        if size > MAX_BYTES:
            raise ImportRefused(f"{path.name} is {size} bytes; the limit is {MAX_BYTES}")
        data = path.read_bytes()
    except FileNotFoundError:
        raise ImportRefused(f"file not found: {path}", code=9) from None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRefused(f"{path.name} is not UTF-8 text") from None
    return text, {"file": path.name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def _parse(path: Path, text: str, key: AssetKey, source: str) -> tuple[list[dict] | None, str | None]:
    try:
        return ManualCsvProvider(path, key, source, content=text).history(key, EARLIEST, date.max), None
    except ProviderError as exc:
        return None, str(exc)


def _date_range(rows: list[dict]) -> tuple[str | None, str | None]:
    dates = sorted(str(r["session_date"])[:10] for r in rows if _is_date(str(r["session_date"])[:10]))
    return (dates[0], dates[-1]) if dates else (None, None)


def _is_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False


def manual_sources(conn: sqlite3.Connection, asset_id: str) -> list[str]:
    """Source labels of manual observations already stored for an asset."""
    return sorted({r[0] for r in conn.execute(
        "SELECT DISTINCT json_extract(r.provenance, '$.source') FROM observations o"
        " JOIN ingest_runs r ON r.id = o.ingest_run_id"
        " WHERE o.asset_id = ? AND o.provider = 'manual'", (asset_id,)) if r[0]})


def restricted_reason(source: str) -> str | None:
    words = set(re.findall(r"[a-z0-9]+", source.lower()))
    return next((why for name, why in RESTRICTED_SOURCES.items() if name in words), None)


def import_csv(
    conn: sqlite3.Connection,
    path: Path,
    key: AssetKey,
    source: str,
    permitted: bool,
    clock: Clock,
    exported_on: date | None = None,
    adjustment: str | None = None,
) -> IngestReport:
    """`adjustment` declares how the file's prices are adjusted ('none', 'split' or
    'split_dividend'). It is required unless the file has an `adjustment` column: the
    importer never guesses, because adjusted and unadjusted prices must not be mixed."""
    source = source.strip()
    if not permitted:
        raise ImportRefused("manual imports need explicit permission (--permitted): confirm you "
                            "are allowed to store this data (source terms or your own export)", code=3)
    if not source:
        raise ImportRefused("--source must say where the data came from")
    why = restricted_reason(source)
    if why:
        raise ImportRefused(f"source {source!r} is not accepted: {why}")
    existing = [s for s in manual_sources(conn, key.asset_id) if s.lower() != source.lower()]
    if existing:
        raise ImportRefused(
            f"{key.asset_id} already has manual data from {existing[0]!r}; importing {source!r} "
            "would mix two sources in one series. Stored observations are append-only, so keep "
            "importing from the same source.")
    text, provenance = _read(path)
    rows, _ = _parse(path, text, key, source)
    basis = _declared_basis(text, adjustment)
    stored = series_basis(conn, key.asset_id, "manual")
    if stored and basis and stored != basis:
        raise ImportRefused(
            f"{key.asset_id} manual prices are stored with adjustment {stored!r}; this file is {basis!r}. "
            "Adjusted and unadjusted prices are never mixed in one series.")
    first, last = _date_range(rows or [])
    provenance.update({
        "source": source, "permitted_by_user": True,
        "rows": len(rows) if rows is not None else None, "first": first, "last": last,
        "exported_on": exported_on.isoformat() if exported_on else None,
        "adjustment": basis or "per-row column",
    })
    provider = ManualCsvProvider(path, key, source, content=text, adjustment=adjustment or "none")
    return ingest(conn, provider, [key], clock, start=EARLIEST, provenance=provenance)


def _file_adjustments(text: str) -> set[str] | None:
    """Values in the file's `adjustment` column, or None if it has no such column."""
    lines = [ln for ln in io.StringIO(text.removeprefix("﻿"), newline="") if not ln.lstrip().startswith("#")]
    reader = csv.DictReader(lines)
    names = {(f or "").strip().lower(): f for f in reader.fieldnames or []}
    if "adjustment" not in names:
        return None
    return {(r.get(names["adjustment"]) or "").strip() for r in reader} - {""}


def _declared_basis(text: str, adjustment: str | None) -> str | None:
    if adjustment is not None and adjustment not in ADJUSTMENTS:
        raise ImportRefused(f"--adjustment must be one of {', '.join(ADJUSTMENTS)}")
    in_file = _file_adjustments(text)
    if adjustment is None and not in_file:
        raise ImportRefused(
            "declare how the prices are adjusted with --adjustment none|split|split_dividend "
            "(see your export's documentation: 'none' = as traded, 'split' = split-adjusted, "
            "'split_dividend' = split- and dividend-adjusted). The importer never guesses.")
    if adjustment is not None and in_file and in_file != {adjustment}:
        raise ImportRefused(f"the file's adjustment column says {sorted(in_file)} but --adjustment "
                            f"{adjustment} was declared")
    if adjustment is not None:
        return adjustment
    return next(iter(in_file)) if len(in_file) == 1 else None


def inspect_csv(
    conn: sqlite3.Connection,
    path: Path,
    key: AssetKey,
    now: datetime,
    provider_order: tuple[str, ...],
) -> dict:
    """Dry run: parse and validate a file with the importer's parser and validation rules,
    without writing. Unlike `import_csv` it does not compare against stored rows
    (duplicates, conflicts), has no source label to check, and reports rows after the last
    completed session as rejects (the import skips them)."""
    text, report = _read(path)
    rows, error = _parse(path, text, key, "inspection")
    cal = calendar_for(key.asset_class, key.venue)
    on_watchlist = conn.execute(
        "SELECT 1 FROM assets WHERE asset_id=? AND status='active'", (key.asset_id,)).fetchone() is not None
    have = {r[0] for r in conn.execute("SELECT DISTINCT provider FROM observations WHERE asset_id=?",
                                       (key.asset_id,))}
    report.update({
        "asset_id": key.asset_id, "error": error, "rows": None, "first": None, "last": None,
        "valid": 0, "would_reject": [], "gaps": [], "unverified_days": 0, "on_watchlist": on_watchlist,
        "calendar_status": cal.status, "calendar_range": [cal.verified_from and cal.verified_from.isoformat(),
                                                          cal.verified_to and cal.verified_to.isoformat()],
        "outranked_by": next((p for p in provider_order if p in have), None),
        "manual_sources": manual_sources(conn, key.asset_id),
        "calendar": cal.code, "data_status": "historical",
        "date_convention": ("one row per UTC day, dated by the candle's start; observed at the "
                            "next 00:00 UTC") if key.asset_class == "crypto"
        else f"one row per {cal.code} session, observed at that session's close",
        "note": "" if on_watchlist else (f"{key.asset_id} is not on the watchlist; importing needs "
                                        f"`mi asset add {key.asset_id} --approve` first (cap 50)."),
    })
    if rows is None:
        return report
    report["rows"] = len(rows)
    report["first"], report["last"] = _date_range(rows)
    info = ManualCsvProvider(path, key, "inspection").info()
    result = validate_rows(key, rows, info, cal, now)
    report["valid"] = len(result.bars)
    report["would_reject"] = [{"session_date": d, "reason": why} for d, why, _ in result.rejections]
    if result.bars:
        held = {b.session_date for b in result.bars}
        report["gaps"] = [d.isoformat() for d in cal.sessions(min(held), max(held)) if d not in held]
        report["unverified_days"] = len(cal.unknown_days(min(held), max(held)))
    return report
