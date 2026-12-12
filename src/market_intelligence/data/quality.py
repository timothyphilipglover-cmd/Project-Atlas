"""Data-quality report on RAW stored bars. Problems are reported, never repaired or filled."""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, timedelta

from ..calendars import CalendarUnknown, calendar_for
from ..registry import AssetKey
from .corporate_actions import effective_actions
from .manifest import series_pairs
from .store import load_series, series_basis

# Common split ratios; a close-to-close jump near one of them, with no recorded action,
# may be an unrecorded corporate action.
SPLIT_CANDIDATES = (1.5, 2, 3, 4, 5, 8, 10, 20, 25, 50, 100)
SPLIT_TOLERANCE = 0.03


def _candidate(prev_close: float, close: float) -> float | None:
    r = prev_close / close
    m = max(r, 1 / r)
    for c in SPLIT_CANDIDATES:
        if abs(m - c) <= SPLIT_TOLERANCE * c:
            return float(c) if r > 1 else 1.0 / c
    return None


def _series_report(conn: sqlite3.Connection, asset_id: str, provider: str, now: datetime) -> dict:
    bars = load_series(conn, asset_id, provider)
    key = AssetKey.from_id(asset_id)
    cal = calendar_for(key.asset_class, key.venue)
    basis = series_basis(conn, asset_id, provider)
    first, last = bars[0].session_date, bars[-1].session_date
    have = {b.session_date for b in bars}
    try:
        missing = [d for d in cal.sessions(first, last) if d not in have]
        unverified = len(cal.unknown_days(first, last))
    except CalendarUnknown:
        missing, unverified = [], 0
    try:
        expected = cal.last_completed_session(now)
        behind = len(cal.sessions(last + timedelta(days=1), expected)) if expected > last else 0
    except (CalendarUnknown, ValueError):
        behind = 0
    repeated = [b.session_date.isoformat() for p, b in zip(bars, bars[1:])
                if (b.open, b.high, b.low, b.close) == (p.open, p.high, p.low, p.close)]
    statuses = sorted({b.data_status for b in bars})

    possible = []
    if key.asset_class == "stock" and basis == "none":
        explained = {a.ex_date for a in effective_actions(conn, asset_id) if a.affects_price}
        for p, b in zip(bars, bars[1:]):
            if b.session_date in explained:
                continue
            ratio = _candidate(p.close, b.close)
            if ratio is not None:
                possible.append({"session_date": b.session_date.isoformat(), "ratio": ratio})

    def flagged(name):
        return [b.session_date.isoformat() for b in bars if name in b.quality_flags.split(",")]

    rejections = Counter(r[0] for r in conn.execute(
        "SELECT reason FROM ingest_rejections WHERE asset_id=? AND provider=?", (asset_id, provider)))
    duplicates = sum(n for reason, n in rejections.items() if reason.startswith("conflicting duplicate"))
    corrections = [{"session_date": r["session_date"], "stored_close": r["stored_close"],
                    "corrected_close": r["corrected_close"]} for r in conn.execute(
        "SELECT c.session_date AS session_date, o.close AS stored_close, c.close AS corrected_close"
        " FROM observation_corrections c JOIN observations o ON o.id = c.observation_id"
        " WHERE c.asset_id=? AND c.provider=? ORDER BY c.session_date, c.id", (asset_id, provider))]
    return {
        "asset_id": asset_id, "provider": provider,
        "data_status": statuses[0] if len(statuses) == 1 else "mixed",
        "adjustment": basis, "bars": len(bars), "first": first.isoformat(), "last": last.isoformat(),
        "gaps": {"count": len(missing), "dates": [d.isoformat() for d in missing[:20]]},
        "unverified_days": unverified, "duplicate_rejections": duplicates, "corrections": corrections,
        "stale": {"behind_sessions": behind, "repeated_bars": repeated},
        "suspicious": {"outlier_return": flagged("outlier_return"), "zero_volume": flagged("zero_volume"),
                       "possible_corporate_action": possible},
        "rejections": dict(sorted(rejections.items())),
    }


def quality_report(conn: sqlite3.Connection, now: datetime, asset_ids: list[str] | None = None) -> list[dict]:
    """One report per stored (asset, provider) series, sorted. Uses raw bars only."""
    return [_series_report(conn, a, p, now) for a, p in series_pairs(conn, asset_ids)]
