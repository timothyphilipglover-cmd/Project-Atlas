"""Deterministic synthetic fixture/replay provider (offline development).

Every bar is SYNTHETIC: generated from a seeded random walk with regime
switches, keyed by the stable asset_id. Prices do not resemble the real asset
and must never be presented as market data. The series starts at FIXTURE_START
and a given session's bar is identical regardless of the requested range, so
incremental fetches and replays are reproducible.

`faults=True` injects malformed rows, duplicates and conflicting values so the
validation path can be exercised; it is off for normal demo use. A small
deterministic fraction of sessions is always missing to exercise gap handling.
"""

from __future__ import annotations

import hashlib
import math
import random
from datetime import date

from ..calendars import calendar_for
from ..registry import AssetKey
from .base import ProviderInfo

FIXTURE_START = date(2024, 1, 2)
GAP_PROBABILITY = 0.004


class FixtureProvider:
    name = "fixture"

    def __init__(self, faults: bool = False):
        self.faults = faults
        self._cache: dict[str, tuple[str, list[dict]]] = {}
        self.requests = 0

    def info(self) -> ProviderInfo:
        return ProviderInfo(
            "fixture", "active", "synthetic", True,
            "deterministic synthetic demo data; not market prices",
        )

    def supports(self, key: AssetKey) -> bool:
        return True

    def metadata(self, key: AssetKey) -> dict:
        cal = calendar_for(key.asset_class, key.venue)
        return {
            "provider": self.name, "asset_id": key.asset_id, "synthetic": True,
            "calendar": cal.code, "timezone": cal.tz, "currency": key.quote_currency,
            "units": "price_per_share" if key.asset_class == "stock" else "price_per_unit",
            "adjustment": "none", "start": FIXTURE_START.isoformat(),
        }

    def history(self, key: AssetKey, start: date, end: date) -> list[dict]:
        self.requests += 1
        rows = [dict(r) for r in self._series(key, end)
                if start.isoformat() <= r["session_date"] <= end.isoformat()]
        if self.faults and rows:
            rows = self._inject_faults(rows)
        return rows

    def latest(self, key: AssetKey, as_of: date) -> dict | None:
        rows = self.history(key, FIXTURE_START, as_of)
        return rows[-1] if rows else None

    # -- generator --------------------------------------------------------------

    def _series(self, key: AssetKey, end: date) -> list[dict]:
        cached = self._cache.get(key.asset_id)
        if cached and cached[0] >= end.isoformat():
            return cached[1]
        seed = int.from_bytes(hashlib.sha256(key.asset_id.encode()).digest()[:8], "big")
        rng = random.Random(seed)
        crypto = key.asset_class == "crypto"
        cal = calendar_for(key.asset_class, key.venue)
        price = math.exp(rng.uniform(math.log(5), math.log(500 if not crypto else 5000)))
        base_vol = rng.uniform(0.012, 0.022) if not crypto else rng.uniform(0.025, 0.05)
        base_volume = rng.uniform(2e5, 5e6)
        drift, vol_mult, regime_left = 0.0, 1.0, 0
        rows = []
        for d in cal.sessions(FIXTURE_START, end, include_unknown=True):
            if regime_left <= 0:
                drift = rng.choice([-1, 0, 0, 1]) * rng.uniform(0.0003, 0.0015)
                vol_mult = rng.choice([0.7, 1.0, 1.0, 1.6])
                regime_left = rng.randint(25, 90)
            regime_left -= 1
            vol = base_vol * vol_mult
            gap = rng.gauss(0, vol * 0.25)
            ret = rng.gauss(drift, vol)
            wick_hi, wick_lo = abs(rng.gauss(0, vol * 0.5)), abs(rng.gauss(0, vol * 0.5))
            volume = base_volume * math.exp(rng.gauss(0, 0.35)) * (1 + 3 * abs(ret) / vol * 0.2)
            missing = rng.random() < GAP_PROBABILITY
            o = price * math.exp(gap)
            c = o * math.exp(ret)
            h = max(o, c) * math.exp(wick_hi)
            lo = min(o, c) * math.exp(-wick_lo)
            price = c
            if missing:
                continue  # deterministic gap: the provider simply has no bar
            rows.append({
                "session_date": d.isoformat(), "open": round(o, 6), "high": round(h, 6),
                "low": round(lo, 6), "close": round(c, 6), "volume": round(volume, 2),
                "currency": key.quote_currency, "adjustment": "none",
            })
        self._cache[key.asset_id] = (end.isoformat(), rows)
        return rows

    @staticmethod
    def _inject_faults(rows: list[dict]) -> list[dict]:
        out = list(rows)
        first = rows[0]
        out.append(dict(first))  # exact duplicate
        bumped = round(first["close"] * 1.01, 6)
        out.append({**first, "close": bumped, "high": max(first["high"], bumped)})  # conflicting duplicate
        out.append({**first, "session_date": "not-a-date"})
        out.append({**rows[-1], "session_date": "2099-01-05"})  # future
        if len(rows) > 2:
            bad = dict(rows[1])
            bad["high"], bad["low"] = bad["low"], bad["high"] * 1.1  # high < low
            out[1] = bad
        if len(rows) > 3:
            out[2] = {**rows[2], "volume": -5}
        if len(rows) > 4:
            out[3] = {k: v for k, v in rows[3].items() if k != "close"}
        return out
