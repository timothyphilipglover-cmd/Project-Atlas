"""Tiingo end-of-day adapter for listed US stocks and ETFs (optional, data-only).

Inactive until the owner stores their own free Tiingo API key in the macOS Keychain
(see keychain.py). Atlas never asks for, prints or logs the key. Returns UNADJUSTED
daily bars (adjustment 'none'); Tiingo's per-day split factors and cash dividends are
exposed separately (`corporate_actions`) so adjustment stays explicit and auditable.

Ids: stock:<MIC>:<TICKER>:USD with MIC XNAS, XNYS or ARCX. Bars are exchange sessions.
Terms and limits: docs/providers/tiingo.md. Nothing here has been exercised against the
live service with a key from this build environment; tests use documented-shape fixtures.
"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from ..keychain import add_command, get_secret
from ..registry import AssetKey
from .base import ProviderError, ProviderInfo, ProviderUnavailable
from .http import request_json

BASE = "https://api.tiingo.com/tiingo/daily"
VENUES = ("XNAS", "XNYS", "ARCX")
EXCHANGE_TO_MIC = {"NASDAQ": "XNAS", "NYSE": "XNYS", "NYSE ARCA": "ARCX", "NYSE MKT": "XASE"}


class TiingoProvider:
    name = "tiingo"

    def __init__(self, key_lookup=None, transport=None):
        self._key_lookup = key_lookup or (lambda: get_secret("tiingo"))
        self._get = transport or (lambda url, headers: request_json(url, headers=headers, timeout=20.0))
        self._key: str | None = None
        self.requests = 0

    def _api_key(self) -> str | None:
        if self._key is None:
            self._key = self._key_lookup()
        return self._key

    def info(self) -> ProviderInfo:
        if not self._api_key():
            return ProviderInfo(self.name, "inactive", "delayed", False,
                                "no Tiingo key in the macOS Keychain; add one with: " + add_command("tiingo"))
        return ProviderInfo(self.name, "active", "delayed", False,
                            "Tiingo end-of-day prices (unadjusted), owner's own key", min_request_interval_s=1.0)

    def supports(self, key: AssetKey) -> bool:
        return key.asset_class == "stock" and key.quote_currency == "USD" and key.venue in VENUES

    def _fetch(self, path: str):
        api_key = self._api_key()
        if not api_key:
            raise ProviderUnavailable("Tiingo key not configured")
        self.requests += 1
        return self._get(f"{BASE}/{path}", {"Authorization": f"Token {api_key}"})

    def history(self, key: AssetKey, start: date, end: date) -> list[dict]:
        if not self.supports(key):
            raise ProviderError(f"{key.asset_id} is not a supported US listing")
        data = self._fetch(f"{quote(key.symbol.lower())}/prices?startDate={start.isoformat()}"
                           f"&endDate={end.isoformat()}&resampleFreq=daily&format=json")
        if not isinstance(data, list):
            raise ProviderError("unexpected Tiingo prices response")
        rows = []
        for r in data:
            if not isinstance(r, dict):
                rows.append(r)
                continue
            rows.append({"session_date": str(r.get("date") or "")[:10] or None, "open": r.get("open"),
                         "high": r.get("high"), "low": r.get("low"), "close": r.get("close"),
                         "volume": r.get("volume"), "currency": "USD", "adjustment": "none"})
        return rows

    def corporate_actions(self, key: AssetKey, start: date, end: date) -> list[dict]:
        """Splits (splitFactor != 1) and cash dividends (divCash > 0) by ex-date."""
        data = self._fetch(f"{quote(key.symbol.lower())}/prices?startDate={start.isoformat()}"
                           f"&endDate={end.isoformat()}&resampleFreq=daily&format=json")
        out = []
        for r in data if isinstance(data, list) else []:
            if not isinstance(r, dict):
                continue
            d = str(r.get("date") or "")[:10]
            split, div = r.get("splitFactor"), r.get("divCash")
            if isinstance(split, (int, float)) and split not in (0, 1):
                out.append({"ex_date": d, "kind": "split", "factor": float(split)})
            if isinstance(div, (int, float)) and div > 0:
                out.append({"ex_date": d, "kind": "cash_dividend", "amount": float(div)})
        return out

    def latest(self, key: AssetKey, as_of: date) -> dict | None:
        from datetime import timedelta

        rows = self.history(key, as_of - timedelta(days=10), as_of)
        return rows[-1] if rows else None

    def metadata(self, key: AssetKey) -> dict:
        meta = self._fetch(quote(key.symbol.lower()))
        if not isinstance(meta, dict):
            raise ProviderError("unexpected Tiingo metadata response")
        exch = str(meta.get("exchangeCode") or "").upper()
        return {"provider": self.name, "asset_id": key.asset_id, "synthetic": False,
                "ticker": meta.get("ticker"), "name": meta.get("name"), "exchange": exch,
                "mic": EXCHANGE_TO_MIC.get(exch), "start": meta.get("startDate"), "end": meta.get("endDate")}
