"""Versioned trading calendars.

Stocks: completed exchange sessions. Crypto: continuous 24/7, one bar per UTC day
(00:00–24:00 UTC), so "1 period" = one elapsed 24-hour period.

Each date is in one of five states: ``open``, ``early_close``, ``special`` (trading takes
place but the published hours may differ; the normal close is used, which is never earlier
than the real one), ``closed`` or ``unknown``. A date is ``unknown`` outside a calendar's
verified range and on every date of an unverified exchange: weekdays there are never
treated as confirmed sessions. Horizon arithmetic (`add_sessions`, strict
`sessions_between`) raises `CalendarUnknown` instead of guessing, so callers abstain.
Data acceptance stays permissive (`may_be_session`): a provider's weekday bar on an
unknown date is stored, flagged ``calendar_unverified``.

Sources, retrieval dates and coverage: docs/calendars.md. Records written before this
module was versioned resolve with the frozen ``cal-v1`` calendars (`calendar_for(...,
version=None)`), so historic forecasts keep their original semantics.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import cached_property
from pathlib import Path
from zoneinfo import TZPATH, ZoneInfo

CALENDAR_SET_VERSION = "cal-2026.12.12.2"  # .1: adds ARCX; .2: adds HLXYZ (trade.xyz perps, UTC weekdays)
LEGACY_VERSION = "cal-v1"
SESSION_STATES = ("open", "early_close", "special")


class CalendarUnknown(ValueError):
    """No verified source says whether this date is a trading session."""


def _d(*ymds):
    return frozenset(date(*x) for x in ymds)


# NYSE Group releases (ICE, 2023-11-10 for 2024; 2024-11-08 for 2025–2027), the
# 2025-01-09 National Day of Mourning release, and nyse.com/markets/hours-calendars
# (retrieved 2026-12-12) for 2026–2028.
_NYSE_HOLIDAYS = _d(
    (2024, 1, 1), (2024, 1, 15), (2024, 2, 19), (2024, 3, 29), (2024, 5, 27), (2024, 6, 19),
    (2024, 7, 4), (2024, 9, 2), (2024, 11, 28), (2024, 12, 25),
    (2025, 1, 1), (2025, 1, 9), (2025, 1, 20), (2025, 2, 17), (2025, 4, 18), (2025, 5, 26),
    (2025, 6, 19), (2025, 7, 4), (2025, 9, 1), (2025, 11, 27), (2025, 12, 25),
    (2026, 1, 1), (2026, 1, 19), (2026, 2, 16), (2026, 4, 3), (2026, 5, 25), (2026, 6, 19),
    (2026, 7, 3), (2026, 9, 7), (2026, 11, 26), (2026, 12, 25),
    (2027, 1, 1), (2027, 1, 18), (2027, 2, 15), (2027, 3, 26), (2027, 5, 31), (2027, 6, 18),
    (2027, 7, 5), (2027, 9, 6), (2027, 11, 25), (2027, 12, 24),
    (2028, 1, 17), (2028, 2, 21), (2028, 4, 14), (2028, 5, 29), (2028, 6, 19), (2028, 7, 4),
    (2028, 9, 4), (2028, 11, 23), (2028, 12, 25),
)
_NYSE_EARLY = tuple((d, time(13, 0)) for d in sorted(_d(
    (2024, 7, 3), (2024, 11, 29), (2024, 12, 24), (2025, 7, 3), (2025, 11, 28), (2025, 12, 24),
    (2026, 11, 27), (2026, 12, 24), (2027, 11, 26), (2028, 7, 3), (2028, 11, 24),
)))
_NYSE_SOURCE = ("NYSE Group holiday and early-closings releases (ICE, 2023-11-10 and 2024-11-08), "
                "ICE release on the 2025-01-09 closure, nyse.com/markets/hours-calendars "
                "(retrieved 2026-12-12)")

# Deutsche Börse: trading calendar 2026 PDF and the 2027–2033 calendar page (retrieved
# 2026-12-12). Only 2026–2028 are encoded. No 2025 calendar is in the archive.
_XETR_HOLIDAYS = _d(
    (2026, 1, 1), (2026, 4, 3), (2026, 4, 6), (2026, 5, 1), (2026, 12, 24), (2026, 12, 25),
    (2026, 12, 31),
    (2027, 1, 1), (2027, 3, 26), (2027, 3, 29), (2027, 12, 24), (2027, 12, 31),
    (2028, 4, 14), (2028, 4, 17), (2028, 5, 1), (2028, 12, 25), (2028, 12, 26),
)
_XETR_SPECIAL = _d((2026, 12, 30), (2027, 12, 30))  # "trading hours may differ"


@dataclass(frozen=True)
class Calendar:
    code: str
    tz: str
    close_time: time
    open_time: time = time(9, 0)
    continuous: bool = False
    holidays: frozenset = frozenset()
    early_closes: tuple = ()
    special_days: frozenset = frozenset()
    verified_from: date | None = None
    verified_to: date | None = None
    status: str = "unverified"  # verified | unverified | legacy
    source: str = ""
    note: str = ""
    version: str = CALENDAR_SET_VERSION
    lenient: bool = False  # cal-v1 semantics: every non-holiday weekday is a session
    utc_days: bool = False  # sessions are whole UTC days (00:00–24:00), on weekdays only

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def verified(self) -> bool:
        return self.continuous or self.status == "verified"

    @cached_property
    def _early(self) -> dict:
        return dict(self.early_closes)

    def covered(self, d: date) -> bool:
        if self.continuous or self.lenient:
            return True
        return self.verified_from is not None and self.verified_from <= d <= self.verified_to

    holidays_known = covered

    def state(self, d: date) -> str:
        if self.continuous:
            return "open"
        if not self.covered(d):
            return "unknown"
        if d.weekday() >= 5 or d in self.holidays:
            return "closed"
        if d in self._early:
            return "early_close"
        if d in self.special_days:
            return "special"
        return "open"

    def is_session(self, d: date) -> bool:
        """Confirmed session (never true on an unknown date)."""
        return self.state(d) in SESSION_STATES

    def may_be_session(self, d: date) -> bool:
        """For data acceptance only: confirmed, or an unknown weekday."""
        s = self.state(d)
        return s in SESSION_STATES or (s == "unknown" and d.weekday() < 5)

    def session_close_utc(self, d: date) -> datetime:
        if self.continuous or self.utc_days:
            return datetime.combine(d + timedelta(days=1), time(0), tzinfo=timezone.utc)
        local = self._early.get(d, self.close_time)
        return datetime.combine(d, local, tzinfo=self.zone).astimezone(timezone.utc)

    def session_open_utc(self, d: date) -> datetime:
        if self.continuous or self.utc_days:
            return datetime.combine(d, time(0), tzinfo=timezone.utc)
        return datetime.combine(d, self.open_time, tzinfo=self.zone).astimezone(timezone.utc)

    def sessions(self, start: date, end: date, include_unknown: bool = False) -> list[date]:
        test = self.may_be_session if include_unknown else self.is_session
        out, d = [], start
        while d <= end:
            if test(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def unknown_days(self, start: date, end: date) -> list[date]:
        return [d for d in self.sessions(start, end, include_unknown=True) if self.state(d) == "unknown"]

    def last_completed_session(self, now: datetime) -> date:
        """Latest (possibly unconfirmed) session whose close is at or before `now`."""
        d = now.astimezone(timezone.utc if self.continuous else self.zone).date()
        for _ in range(30):
            if self.may_be_session(d) and self.session_close_utc(d) <= now:
                return d
            d -= timedelta(days=1)
        raise ValueError("no completed session in the last 30 days")  # pragma: no cover

    def add_sessions(self, d: date, n: int) -> date:
        """The n-th confirmed session strictly after d (n >= 1); raises on unknown dates."""
        if n < 1:
            raise ValueError("n must be >= 1")
        count = 0
        while count < n:
            d += timedelta(days=1)
            s = self.state(d)
            if s == "unknown":
                raise CalendarUnknown(f"{self.code} has no verified calendar for {d}")
            if s in SESSION_STATES:
                count += 1
        return d

    def sessions_between(self, a: date, b: date, include_unknown: bool = False) -> int:
        """Number of sessions in (a, b]. Strict mode raises if any date there is unknown."""
        if b <= a:
            return 0
        if not include_unknown and self.unknown_days(a + timedelta(days=1), b):
            raise CalendarUnknown(f"{self.code} has unverified dates between {a} and {b}")
        return len(self.sessions(a + timedelta(days=1), b, include_unknown))


CRYPTO = Calendar("CRYPTO24x7", "UTC", time(0), time(0), continuous=True, status="verified",
                  source="definition: UTC calendar days (spec convention)",
                  note="continuous; daily bars are UTC calendar days")
_US = dict(tz="America/New_York", close_time=time(16, 0), open_time=time(9, 30),
           holidays=_NYSE_HOLIDAYS, early_closes=_NYSE_EARLY, verified_from=date(2024, 1, 1),
           verified_to=date(2028, 12, 31), status="verified")

_CALENDARS = {
    "XNYS": Calendar("XNYS", **_US, source=_NYSE_SOURCE,
                     note="verified 2024–2028: holidays and 1:00 p.m. early closes"),
    "XNAS": Calendar("XNAS", **_US, source=_NYSE_SOURCE + "; Nasdaq alert ETA2026-69 (2026-11-13) "
                     "confirms Thanksgiving 2026. Nasdaq's own calendar page was not retrievable",
                     note="verified 2024–2028 from the NYSE Group schedule (Nasdaq's own calendar "
                          "not retrieved); holidays and 1:00 p.m. early closes"),
    # trade.xyz perpetuals on Hyperliquid (venue HLXYZ): one bar per UTC day, as Hyperliquid
    # serves them. Weekend days are excluded: from Friday evening to Sunday evening ET every
    # xyz market is priced by trade.xyz's internal oracle (30-min EMA), not by the market it
    # references, so weekend bars are not evidence about the underlying. NYSE holidays are
    # excluded for the same reason (US equities, ETFs and index futures are closed). The
    # weekday UTC close (19:00/20:00 ET) falls inside the external pricing window.
    "HLXYZ": Calendar("HLXYZ", "UTC", time(0), time(0), utc_days=True, holidays=_NYSE_HOLIDAYS,
                      verified_from=date(2024, 1, 1), verified_to=date(2028, 12, 31), status="verified",
                      source="docs.trade.xyz oracle-price, external-price and specification index "
                             "(retrieved 2026-12-12); " + _NYSE_SOURCE,
                      note="UTC-day bars on weekdays; weekends and NYSE holidays excluded (internal "
                           "oracle pricing). Non-US index markets (JP225, KR200, NIFTY) keep their own "
                           "local holidays, which are not encoded"),
    # NYSE Arca equities (e.g. SOXL) follow the NYSE Group holiday and early-close releases.
    "ARCX": Calendar("ARCX", **_US, source=_NYSE_SOURCE + " (NYSE Arca is an NYSE Group market)",
                     note="verified 2024–2028 from the NYSE Group schedule; holidays and 1:00 p.m. "
                          "early closes"),
    "XETR": Calendar("XETR", "Europe/Berlin", time(17, 30), time(9, 0), holidays=_XETR_HOLIDAYS,
                     special_days=_XETR_SPECIAL, verified_from=date(2026, 1, 1),
                     verified_to=date(2028, 12, 31), status="verified",
                     source="Deutsche Börse trading calendar 2026 (PDF) and 2027–2033 calendar page "
                            "(retrieved 2026-12-12)",
                     note="verified 2026–2028 (future years 'not excluded' from change); close = end "
                          "of continuous trading 17:30, the closing auction prints minutes later; "
                          "2024–2025 unverified"),
    "XTKS": Calendar("XTKS", "Asia/Tokyo", time(15, 30), time(9, 0),
                     source="none: jpx.co.jp calendar returned HTTP 403 (2026-12-12)",
                     note="unverified: no confirmed sessions; forecasts abstain"),
}


def _unknown_venue(venue: str) -> Calendar:
    return Calendar(venue, "UTC", time(23, 59), source="none",
                    note=f"unknown venue {venue}: no calendar; weekday approximation for data "
                         "acceptance only, no confirmed sessions")


# --- frozen cal-v1 (records without a calendar_version) ----------------------------
_V1_US_HOLIDAYS = frozenset(d for d in _NYSE_HOLIDAYS if d.year <= 2027)
_V1 = {
    "XNAS": Calendar("XNAS", "America/New_York", time(16, 0), holidays=_V1_US_HOLIDAYS,
                     status="legacy", lenient=True, version=LEGACY_VERSION,
                     note="cal-v1: NYSE holidays 2024–2027, no early closes"),
    "XETR": Calendar("XETR", "Europe/Berlin", time(17, 30), status="legacy", lenient=True,
                     version=LEGACY_VERSION, note="cal-v1: weekday approximation"),
    "XTKS": Calendar("XTKS", "Asia/Tokyo", time(15, 30), status="legacy", lenient=True,
                     version=LEGACY_VERSION, note="cal-v1: weekday approximation"),
}
_V1["XNYS"] = Calendar("XNYS", **{k: getattr(_V1["XNAS"], k) for k in (
    "tz", "close_time", "holidays", "status", "lenient", "version", "note")})

_CURRENT = object()


def calendar_for(asset_class: str, venue: str, version=_CURRENT) -> Calendar:
    """The current calendar, or the frozen cal-v1 one when `version` is None/'cal-v1'."""
    if asset_class == "crypto":
        return _CALENDARS["HLXYZ"] if venue == "HLXYZ" else CRYPTO
    if version is None or version == LEGACY_VERSION:
        return _V1.get(venue) or Calendar(venue, "UTC", time(23, 59), status="legacy", lenient=True,
                                          version=LEGACY_VERSION, note="cal-v1: weekday approximation")
    return _CALENDARS.get(venue) or _unknown_venue(venue)


def tzdata_version() -> str:
    """Version of the system tz database that zoneinfo reads (runtime is stdlib-only)."""
    for base in TZPATH:
        p = Path(base) / "+VERSION"
        if p.is_file():
            return p.read_text().strip()
    return "unknown"


def calendar_version() -> str:
    """Recorded with new forecasts and ingest runs: calendar tables + tz database."""
    return f"{CALENDAR_SET_VERSION}+tz{tzdata_version()}"


def coverage() -> list[dict]:
    out = []
    for c in (CRYPTO, *_CALENDARS.values()):
        out.append({
            "calendar": c.code, "status": c.status, "tz": c.tz,
            "hours": "24h UTC days" if c.continuous else "UTC weekdays" if c.utc_days else f"{c.open_time:%H:%M}–{c.close_time:%H:%M} local",
            "verified_from": c.verified_from.isoformat() if c.verified_from else None,
            "verified_to": c.verified_to.isoformat() if c.verified_to else None,
            "early_closes": [d.isoformat() for d, _ in c.early_closes],
            "special_days": sorted(d.isoformat() for d in c.special_days),
            "source": c.source, "note": c.note, "version": calendar_version(),
        })
    return out
