"""Versioned forecast conventions (horizons, reference, endpoint, neutral band).

CONVENTION v2 (conv-v2, 2026-12-12; conv-v1 records keep their stored endpoints)
- Horizons: 1–5. Stocks: n completed exchange trading sessions. Crypto: n elapsed
  24-hour periods (UTC daily bars).
- Reference: close of the latest completed bar observable at the forecast time
  (bar.observed_at <= as_of), from a single provider.
- Endpoint: close of the n-th session after the reference session (calendar
  sessions, not row offsets, so gaps cannot shorten a horizon). Evaluation
  deadline = endpoint session close in UTC.
- Return r = endpoint_close / reference_close - 1, same provider and currency.
- Direction: up if r > band, down if r < -band, otherwise neutral (reported
  separately). Default band 0 until validated.
- Missing endpoint bar: outcome "missing" once the grace period has passed; it is
  never substituted with a neighbouring bar.
- v2: sessions come from the versioned calendar (holidays, early closes, DST). The
  endpoint is counted from the calendar's latest completed session at the forecast
  time; if the reference bar is not that session (missing or late data), the forecast
  abstains rather than shortening the horizon. If the calendar cannot confirm every
  date up to the endpoint, there is no endpoint and the forecast abstains. The
  calendar version is stored with each forecast.
"""

from __future__ import annotations

from datetime import date

from ..calendars import Calendar, CalendarUnknown

CONVENTION_VERSION = "conv-v2"
MISSING_GRACE_SESSIONS = 3


def horizon_unit(asset_class: str, venue: str | None = None) -> str:
    """'session' when the instrument's calendar has sessions (stocks, trade.xyz perps), else '24h'."""
    if asset_class == "stock":
        return "session"
    if venue is not None:
        from ..calendars import calendar_for

        try:
            return "24h" if calendar_for(asset_class, venue).code.startswith("CRYPTO") else "session"
        except Exception:
            return "24h"
    return "24h"


def endpoint_session(cal: Calendar, reference: date, n: int) -> date:
    return cal.add_sessions(reference, n)


def direction_of(ret: float, band: float) -> str:
    if ret > band:
        return "up"
    if ret < -band:
        return "down"
    return "neutral"


def label(bars_by_date: dict, cal: Calendar, reference: date, n: int, band: float):
    """(direction, return, endpoint_bar) or None if the endpoint bar is absent."""
    ref = bars_by_date.get(reference)
    try:
        end = bars_by_date.get(endpoint_session(cal, reference, n))
    except CalendarUnknown:
        return None
    if ref is None or end is None:
        return None
    r = end.close / ref.close - 1
    return direction_of(r, band), r, end
