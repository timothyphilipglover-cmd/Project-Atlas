"""Trading calendars.

Stocks: completed exchange sessions. Crypto: continuous 24/7, one bar per UTC day
(00:00–24:00 UTC), so "1 period" = one elapsed 24-hour period.

US holidays (XNAS/XNYS) are an explicit table for 2024–2027 from the published
NYSE holiday schedule; early closes are not modelled. Other venues use a weekday
approximation and are marked `verified=False` so the UI can show that limitation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

_US_HOLIDAYS = {
    date(2024, 1, 1), date(2024, 1, 15), date(2024, 2, 19), date(2024, 3, 29), date(2024, 5, 27),
    date(2024, 6, 19), date(2024, 7, 4), date(2024, 9, 2), date(2024, 11, 28), date(2024, 12, 25),
    date(2025, 1, 1), date(2025, 1, 9), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18),
    date(2025, 5, 26), date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27),
    date(2025, 12, 25),
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31),
    date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
}
_US_TABLE_YEARS = range(2024, 2028)


@dataclass(frozen=True)
class Calendar:
    code: str
    tz: str
    close_time: time
    continuous: bool = False
    holidays: frozenset = frozenset()
    holiday_years: tuple = ()
    verified: bool = False
    note: str = ""

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    def is_session(self, d: date) -> bool:
        if self.continuous:
            return True
        return d.weekday() < 5 and d not in self.holidays

    def holidays_known(self, d: date) -> bool:
        return self.continuous or d.year in self.holiday_years

    def session_close_utc(self, d: date) -> datetime:
        if self.continuous:
            return datetime.combine(d + timedelta(days=1), time(0), tzinfo=timezone.utc)
        return datetime.combine(d, self.close_time, tzinfo=self.zone).astimezone(timezone.utc)

    def session_open_utc(self, d: date) -> datetime:
        if self.continuous:
            return datetime.combine(d, time(0), tzinfo=timezone.utc)
        return datetime.combine(d, time(9, 0), tzinfo=self.zone).astimezone(timezone.utc)

    def sessions(self, start: date, end: date) -> list[date]:
        out, d = [], start
        while d <= end:
            if self.is_session(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def last_completed_session(self, now: datetime) -> date:
        d = now.astimezone(self.zone).date() if not self.continuous else now.astimezone(timezone.utc).date()
        for _ in range(30):
            if self.is_session(d) and self.session_close_utc(d) <= now:
                return d
            d -= timedelta(days=1)
        raise ValueError("no completed session in the last 30 days")  # pragma: no cover

    def add_sessions(self, d: date, n: int) -> date:
        """The n-th session strictly after d (n >= 1)."""
        if n < 1:
            raise ValueError("n must be >= 1")
        count = 0
        while count < n:
            d += timedelta(days=1)
            if self.is_session(d):
                count += 1
        return d

    def sessions_between(self, a: date, b: date) -> int:
        """Number of sessions in (a, b]."""
        return len(self.sessions(a + timedelta(days=1), b)) if b > a else 0


CRYPTO = Calendar("CRYPTO24x7", "UTC", time(0), continuous=True, verified=True,
                  note="continuous; daily bars are UTC calendar days")
US = dict(tz="America/New_York", close_time=time(16, 0), holidays=frozenset(_US_HOLIDAYS),
          holiday_years=tuple(_US_TABLE_YEARS), verified=True,
          note="NYSE holiday table 2024–2027; early closes not modelled")

_CALENDARS = {
    "XNAS": Calendar("XNAS", **US),
    "XNYS": Calendar("XNYS", **US),
    "XETR": Calendar("XETR", "Europe/Berlin", time(17, 30),
                     note="weekday approximation; holidays unverified"),
    "XTKS": Calendar("XTKS", "Asia/Tokyo", time(15, 30),
                     note="weekday approximation; holidays unverified"),
}


def calendar_for(asset_class: str, venue: str) -> Calendar:
    if asset_class == "crypto":
        return CRYPTO
    return _CALENDARS.get(venue) or Calendar(
        venue, "UTC", time(23, 59), note=f"unknown venue {venue}: UTC weekday approximation"
    )
