"""Validation and normalisation of raw provider rows into daily bars.

Rules: required fields, ISO dates, finite numbers, positive prices, non-negative
volume, OHLC consistency, quote-currency match, trading-calendar sessions, no
incomplete/future bars, duplicate/conflict detection. Invalid rows are rejected
with a reason, never repaired; gaps are reported, never filled.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime

from ..calendars import Calendar
from ..providers.base import ProviderInfo
from ..registry import AssetKey

REQUIRED = ("session_date", "open", "high", "low", "close", "volume")
ADJUSTMENTS = ("none", "split", "split_dividend")
OUTLIER_LOG_RETURN = {"stock": 0.35, "crypto": 0.60}


@dataclass(frozen=True)
class Bar:
    asset_id: str
    provider: str
    session_date: date
    period_start: datetime
    observed_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    currency: str
    units: str
    adjustment: str
    data_status: str
    is_synthetic: bool
    quality_flags: tuple = ()
    raw_hash: str = ""


@dataclass
class ValidationResult:
    bars: list[Bar] = field(default_factory=list)
    rejections: list[tuple[str | None, str, dict]] = field(default_factory=list)
    batch_duplicates: int = 0


def _num(row: dict, name: str) -> float:
    value = row.get(name)
    if value is None or value == "":
        raise ValueError(f"missing {name}")
    if isinstance(value, bool):
        raise ValueError(f"{name} is not numeric")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} is not numeric") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} is not finite")
    return number


def raw_hash(values: dict) -> str:
    canon = json.dumps(values, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def validate_rows(
    key: AssetKey,
    rows: list[dict],
    info: ProviderInfo,
    calendar: Calendar,
    now: datetime,
    prev_close: float | None = None,
) -> ValidationResult:
    result = ValidationResult()
    units = "price_per_share" if key.asset_class == "stock" else "price_per_unit"
    candidates: dict[date, list[tuple[Bar, dict]]] = {}

    for row in rows:
        if not isinstance(row, dict):
            result.rejections.append((None, "row is not a record", {"row": repr(row)[:200]}))
            continue
        raw_date = row.get("session_date")
        try:
            missing = [f for f in REQUIRED if row.get(f) in (None, "")]
            if missing:
                raise ValueError(f"missing field(s): {', '.join(missing)}")
            try:
                d = date.fromisoformat(str(raw_date)[:10])
                if len(str(raw_date)) not in (10,) and "T" not in str(raw_date):
                    raise ValueError
            except ValueError:
                raise ValueError("invalid session_date") from None
            o, h, lo, c, v = (_num(row, f) for f in ("open", "high", "low", "close", "volume"))
            if min(o, h, lo, c) <= 0:
                raise ValueError("non-positive price")
            if v < 0:
                raise ValueError("negative volume")
            if lo > h or lo > min(o, c) or h < max(o, c):
                raise ValueError("inconsistent OHLC (low/high do not bound open/close)")
            currency = str(row.get("currency") or key.quote_currency).upper()
            if currency != key.quote_currency:
                raise ValueError(f"currency {currency} does not match asset quote {key.quote_currency}")
            adjustment = str(row.get("adjustment") or "none")
            if adjustment not in ADJUSTMENTS:
                raise ValueError(f"unknown adjustment {adjustment!r}")
            if not calendar.may_be_session(d):
                raise ValueError(f"{d} is not a {calendar.code} trading session")
            observed_at = calendar.session_close_utc(d)
            if observed_at > now:
                raise ValueError("bar not complete at ingestion time (future or in-progress session)")
        except ValueError as exc:
            result.rejections.append((str(raw_date) if raw_date else None, str(exc), _safe(row)))
            continue
        values = {"d": d.isoformat(), "o": o, "h": h, "l": lo, "c": c, "v": v,
                  "cur": currency, "adj": adjustment}
        bar = Bar(
            asset_id=key.asset_id, provider=info.name, session_date=d,
            period_start=calendar.session_open_utc(d), observed_at=observed_at,
            open=o, high=h, low=lo, close=c, volume=v, currency=currency, units=units,
            adjustment=adjustment, data_status=info.data_status, is_synthetic=info.is_synthetic,
            raw_hash=raw_hash(values),
        )
        candidates.setdefault(d, []).append((bar, row))

    accepted: list[Bar] = []
    for d in sorted(candidates):
        group = candidates[d]
        hashes = {b.raw_hash for b, _ in group}
        if len(hashes) > 1:
            for _, row in group:
                result.rejections.append((d.isoformat(), "conflicting duplicate rows in batch", _safe(row)))
            continue
        result.batch_duplicates += len(group) - 1
        accepted.append(group[0][0])

    # Outlier flags (kept but flagged; never smoothed or replaced).
    threshold = OUTLIER_LOG_RETURN[key.asset_class]
    last = prev_close
    for bar in accepted:
        flags = []
        if last is not None and abs(math.log(bar.close / last)) > threshold:
            flags.append("outlier_return")
        if bar.volume == 0:
            flags.append("zero_volume")
        day = calendar.state(bar.session_date)
        if day == "unknown":
            flags.append("calendar_unverified")
        elif day == "special":
            flags.append("special_hours")
        result.bars.append(_with_flags(bar, flags) if flags else bar)
        last = bar.close
    return result


def _with_flags(bar: Bar, flags: list[str]) -> Bar:
    from dataclasses import replace

    return replace(bar, quality_flags=tuple(flags))


def _safe(row: dict) -> dict:
    """Bounded, stringified copy of an untrusted row for the rejection log."""
    out = {}
    for k, v in list(row.items())[:20]:
        out[str(k)[:40]] = str(v)[:80]
    return out
