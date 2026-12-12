"""Read access to stored observations and data freshness.

A series always comes from ONE provider (never stitched across providers or
quote currencies). Provider preference follows config `providers.enabled` order.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..calendars import calendar_for, calendar_version
from ..clock import parse_utc, utc_iso
from ..registry import AssetKey


@dataclass(frozen=True)
class StoredBar:
    id: int
    session_date: date
    observed_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    provider: str
    data_status: str
    is_synthetic: bool
    quality_flags: str


def _row_to_bar(r) -> StoredBar:
    return StoredBar(
        r["id"], date.fromisoformat(r["session_date"]), parse_utc(r["observed_at"]), r["open"],
        r["high"], r["low"], r["close"], r["volume"], r["provider"], r["data_status"],
        bool(r["is_synthetic"]), r["quality_flags"],
    )


def preferred_provider(conn: sqlite3.Connection, asset_id: str, order: tuple[str, ...]) -> str | None:
    have = {r[0] for r in conn.execute(
        "SELECT DISTINCT provider FROM observations WHERE asset_id=?", (asset_id,))}
    for name in (*order, "manual"):
        if name in have:
            return name
    return sorted(have)[0] if have else None


def series_basis(conn: sqlite3.Connection, asset_id: str, provider: str) -> str | None:
    """The adjustment basis of one stored series: 'none', 'split' or 'split_dividend';
    'mixed' if (legacy) rows disagree; None if the series is empty."""
    found = [r[0] for r in conn.execute(
        "SELECT DISTINCT adjustment FROM observations WHERE asset_id=? AND provider=?", (asset_id, provider))]
    return found[0] if len(found) == 1 else ("mixed" if found else None)


def load_series(
    conn: sqlite3.Connection,
    asset_id: str,
    provider: str,
    available_at: datetime | None = None,
) -> list[StoredBar]:
    """Bars observable at `available_at` (observed_at <= available_at). This is
    the as-of guard: nothing after the forecast time can enter a feature."""
    sql = "SELECT * FROM observations WHERE asset_id=? AND provider=? AND interval='1d'"
    params: list = [asset_id, provider]
    if available_at is not None:
        sql += " AND observed_at <= ?"
        params.append(utc_iso(available_at))
    sql += " ORDER BY session_date"
    return [_row_to_bar(r) for r in conn.execute(sql, params)]


def latest_bar(conn: sqlite3.Connection, asset_id: str, provider: str,
               available_at: datetime | None = None) -> StoredBar | None:
    """The newest bar from ONE provider observable at `available_at`."""
    sql = "SELECT * FROM observations WHERE asset_id=? AND provider=? AND interval='1d'"
    params: list = [asset_id, provider]
    if available_at is not None:
        sql += " AND observed_at <= ?"
        params.append(utc_iso(available_at))
    row = conn.execute(sql + " ORDER BY session_date DESC LIMIT 1", params).fetchone()
    return _row_to_bar(row) if row else None


@dataclass(frozen=True)
class Freshness:
    asset_id: str
    provider: str | None
    state: str  # current | stale | incomplete | unavailable
    data_status: str | None
    is_synthetic: bool
    latest_session: date | None
    latest_observed_at: datetime | None
    expected_session: date
    sessions_behind: int
    missing_recent: tuple[date, ...]
    calendar: str
    calendar_note: str
    calendar_version: str = ""
    unverified_days: int = 0  # weekdays in the window no calendar confirms (gaps not assessed)

    @property
    def label(self) -> str:
        if self.state == "unavailable":
            return "unavailable"
        return f"{self.data_status} · {self.state}"


def assess_freshness(
    conn: sqlite3.Connection,
    key: AssetKey,
    now: datetime,
    provider_order: tuple[str, ...] = ("fixture",),
    stale_after: int = 1,
    window: int = 60,
) -> Freshness:
    cal = calendar_for(key.asset_class, key.venue)
    expected = cal.last_completed_session(now)
    provider = preferred_provider(conn, key.asset_id, provider_order)
    if provider is None:
        return Freshness(key.asset_id, None, "unavailable", None, False, None, None, expected, 0, (),
                         cal.code, cal.note)
    bars = load_series(conn, key.asset_id, provider, now)
    if not bars:
        return Freshness(key.asset_id, provider, "unavailable", None, False, None, None, expected, 0, (),
                         cal.code, cal.note)
    latest = bars[-1]
    behind = cal.sessions_between(latest.session_date, expected, include_unknown=True)
    have = {b.session_date for b in bars}
    window_start = latest.session_date - timedelta(days=int(window * 1.6) + 5)
    expected_sessions = [d for d in cal.sessions(max(window_start, bars[0].session_date), latest.session_date)]
    missing = tuple(d for d in expected_sessions[-window:] if d not in have)
    unverified = len(cal.unknown_days(max(window_start, bars[0].session_date), expected))
    if behind > stale_after:
        state = "stale"
    elif missing:
        state = "incomplete"
    else:
        state = "current"
    return Freshness(key.asset_id, provider, state, latest.data_status, latest.is_synthetic,
                     latest.session_date, latest.observed_at, expected, behind, missing,
                     cal.code, cal.note, calendar_version(), unverified)
