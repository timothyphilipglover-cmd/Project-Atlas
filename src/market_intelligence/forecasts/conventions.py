"""Versioned forecast conventions (horizons, reference, endpoint, neutral band).

CONVENTION v1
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
"""

from __future__ import annotations

from datetime import date

from ..calendars import Calendar

CONVENTION_VERSION = "conv-v1"
MISSING_GRACE_SESSIONS = 3


def horizon_unit(asset_class: str) -> str:
    return "session" if asset_class == "stock" else "24h"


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
    end = bars_by_date.get(endpoint_session(cal, reference, n))
    if ref is None or end is None:
        return None
    r = end.close / ref.close - 1
    return direction_of(r, band), r, end
