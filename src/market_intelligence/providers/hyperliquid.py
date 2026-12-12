"""Hyperliquid public Info API adapter (read-only; no account, no keys, no orders).

Hyperliquid is the venue behind the owner's instrument list: its main perpetuals dex
lists crypto perps (BTC, ETH, SOL, HYPE, ...) and builder-deployed HIP-3 dexes list
perpetuals that track shares, ETFs, indices, commodities and pre-IPO companies
(e.g. ``xyz:NVDA``, ``xyz:SP500``, ``xyz:GOLD``, ``xyz:ANT``).

Identity: every Hyperliquid market is a *perpetual future quoted in USDC*, never the
share or coin itself. Stable ids use asset_class ``crypto`` (the venue trades 24/7 and
daily bars are UTC days), venue ``HYPERLIQUID`` for the main dex or ``HL<DEX>`` for a
HIP-3 dex, the market's symbol and quote ``USDC``:

    crypto:HYPERLIQUID:BTC:USDC        crypto:HLXYZ:NVDA:USDC

The assets table's ``instrument_type`` says what the perp tracks (equity_perp,
index_perp, pre_ipo_perp, ...), so a perp on a private company is never shown as a
listed stock.

Only completed UTC-day candles are returned; the in-progress day is dropped. For the
trade.xyz dex (venue HLXYZ) weekend and NYSE-holiday candles are dropped too: on those days
trade.xyz prices every market with its internal oracle, not the referenced market (see
calendars.HLXYZ). Bars are untrusted input and go through data.validation like every other
provider.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from ..calendars import calendar_for
from ..registry import AssetKey
from .base import ProviderError, ProviderInfo, ProviderUnavailable
from .http import request_json

API_URL = "https://api.hyperliquid.xyz/info"
MAIN_VENUE = "HYPERLIQUID"
VENUE_PREFIX = "HL"
QUOTE = "USDC"
DAY_MS = 86_400_000
NOTE = ("Hyperliquid public Info API: completed UTC-day candles of USDC-quoted perpetuals "
        "(read-only, no account)")


def venue_for_dex(dex: str | None) -> str:
    return MAIN_VENUE if not dex else f"{VENUE_PREFIX}{dex.upper()}"


def dex_for_venue(venue: str) -> str | None:
    """'' for the main dex, the HIP-3 dex name for HL<DEX> venues, None if not Hyperliquid."""
    if venue == MAIN_VENUE:
        return ""
    if venue.startswith(VENUE_PREFIX) and len(venue) > len(VENUE_PREFIX) and venue != "HLSPOT":
        return venue[len(VENUE_PREFIX):].lower()
    return None


@dataclass(frozen=True)
class Market:
    """One perpetual market as listed in Hyperliquid's metadata (as of `fetched_at`)."""

    dex: str  # '' = main dex
    coin: str  # exact Hyperliquid coin name, e.g. 'BTC', 'kPEPE', 'xyz:NVDA'
    symbol: str  # upper-case symbol without the dex prefix
    delisted: bool
    max_leverage: int | None
    mark_px: float | None
    oracle_px: float | None
    day_notional_volume: float | None
    open_interest: float | None
    funding: float | None
    fetched_at: str
    extra: dict = field(default_factory=dict)

    @property
    def asset_id(self) -> str:
        return f"crypto:{venue_for_dex(self.dex)}:{self.symbol}:{QUOTE}"

    def to_dict(self) -> dict:
        return {"dex": self.dex or "main", "coin": self.coin, "symbol": self.symbol, "asset_id": self.asset_id,
                "delisted": self.delisted, "max_leverage": self.max_leverage, "mark_px": self.mark_px,
                "oracle_px": self.oracle_px, "day_notional_volume": self.day_notional_volume,
                "open_interest": self.open_interest, "funding": self.funding, "fetched_at": self.fetched_at}


def _f(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


class HyperliquidProvider:
    name = "hyperliquid"

    def __init__(self, transport=None, now=None, catalogue_ttl_s: float = 600.0):
        self._post = transport or (lambda body: request_json(API_URL, body, timeout=15.0))
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._ttl = catalogue_ttl_s
        self._catalogue: tuple[float, list[Market]] | None = None
        self._dexes: list[str] | None = None
        self.requests = 0

    # -- contract ----------------------------------------------------------------
    def info(self) -> ProviderInfo:
        # Request weight: the docs give the info endpoint an aggregated per-IP budget; a
        # conservative minimum spacing keeps a 50-asset refresh far below it.
        return ProviderInfo(self.name, "active", "live", False, NOTE, min_request_interval_s=0.35)

    def supports(self, key: AssetKey) -> bool:
        return key.asset_class == "crypto" and key.quote_currency == QUOTE and dex_for_venue(key.venue) is not None

    def coin_for(self, key: AssetKey) -> str:
        """The exact Hyperliquid coin name for a stable id (case restored from metadata)."""
        if not self.supports(key):
            raise ProviderError(f"{key.asset_id} is not a Hyperliquid market id")
        dex = dex_for_venue(key.venue)
        for m in self.catalogue():
            if m.dex == dex and m.symbol == key.symbol:
                return m.coin
        raise ProviderError(f"{key.asset_id}: no such market in Hyperliquid metadata")

    def history(self, key: AssetKey, start: date, end: date) -> list[dict]:
        coin = self.coin_for(key)
        start_ms = _ms(datetime.combine(start, datetime.min.time(), timezone.utc))
        end_ms = _ms(datetime.combine(end, datetime.min.time(), timezone.utc)) + DAY_MS - 1
        candles = self._call({"type": "candleSnapshot",
                              "req": {"coin": coin, "interval": "1d", "startTime": start_ms, "endTime": end_ms}})
        if not isinstance(candles, list):
            raise ProviderError("unexpected candleSnapshot response")
        now_ms = _ms(self._now())
        cal = calendar_for(key.asset_class, key.venue)
        rows = []
        for c in candles:
            if not isinstance(c, dict):
                rows.append(c)  # validation rejects and records it
                continue
            t, close_t = c.get("t"), c.get("T")
            if not isinstance(t, (int, float)) or not isinstance(close_t, (int, float)):
                rows.append({"session_date": None, "raw": str(c)[:200]})
                continue
            if close_t >= now_ms:
                continue  # in-progress UTC day: never stored as a completed bar
            d = datetime.fromtimestamp(t / 1000, timezone.utc).date()
            if not start <= d <= end or not cal.may_be_session(d):
                continue  # outside the window, or an internally priced (off-market) day
            rows.append({"session_date": d.isoformat(), "open": c.get("o"), "high": c.get("h"),
                         "low": c.get("l"), "close": c.get("c"), "volume": c.get("v"),
                         "currency": QUOTE, "adjustment": "none"})
        return rows

    def latest(self, key: AssetKey, as_of: date) -> dict | None:
        rows = self.history(key, as_of - timedelta(days=7), as_of)
        return rows[-1] if rows else None

    def metadata(self, key: AssetKey) -> dict:
        coin = self.coin_for(key)
        for m in self.catalogue():
            if m.coin == coin:
                return {"provider": self.name, "asset_id": key.asset_id, "synthetic": False,
                        "instrument": "perpetual future", "quote": QUOTE,
                        "calendar": calendar_for(key.asset_class, key.venue).code,
                        **m.to_dict()}
        raise ProviderError(f"{key.asset_id}: no metadata")  # pragma: no cover - coin_for checked

    # -- catalogue (metadata for resolution and discovery) -------------------------
    def dexes(self) -> list[str]:
        if self._dexes is None:
            listed = self._call({"type": "perpDexs"})
            if not isinstance(listed, list):
                raise ProviderError("unexpected perpDexs response")
            self._dexes = [""] + [d["name"] for d in listed if isinstance(d, dict) and isinstance(d.get("name"), str)]
        return self._dexes

    def catalogue(self, refresh: bool = False) -> list[Market]:
        """Every perpetual market on the main dex and all HIP-3 dexes, with live contexts."""
        if self._catalogue and not refresh and time.monotonic() - self._catalogue[0] < self._ttl:
            return self._catalogue[1]
        fetched = self._now().isoformat(timespec="seconds")
        markets: list[Market] = []
        for dex in self.dexes():
            body = {"type": "metaAndAssetCtxs"}
            if dex:
                body["dex"] = dex
            resp = self._call(body)
            if not (isinstance(resp, list) and len(resp) == 2 and isinstance(resp[0], dict)):
                raise ProviderError(f"unexpected metaAndAssetCtxs response for dex {dex or 'main'}")
            universe, ctxs = resp[0].get("universe") or [], resp[1] or []
            for u, ctx in zip(universe, ctxs):
                coin = u.get("name") if isinstance(u, dict) else None
                if not isinstance(coin, str) or not coin:
                    continue
                symbol = (coin.split(":", 1)[1] if ":" in coin else coin).upper()
                ctx = ctx if isinstance(ctx, dict) else {}
                markets.append(Market(
                    dex=dex, coin=coin, symbol=symbol, delisted=bool(u.get("isDelisted", False)),
                    max_leverage=u.get("maxLeverage") if isinstance(u.get("maxLeverage"), int) else None,
                    mark_px=_f(ctx.get("markPx")), oracle_px=_f(ctx.get("oraclePx")),
                    day_notional_volume=_f(ctx.get("dayNtlVlm")), open_interest=_f(ctx.get("openInterest")),
                    funding=_f(ctx.get("funding")), fetched_at=fetched,
                    extra={k: u[k] for k in ("onlyIsolated", "marginMode", "growthMode") if k in u}))
        self._catalogue = (time.monotonic(), markets)
        return markets

    def quotes(self, keys: list[AssetKey]) -> dict[str, dict]:
        """Current mark/oracle prices for supported keys from one catalogue refresh."""
        wanted = {(dex_for_venue(k.venue), k.symbol): k.asset_id for k in keys if self.supports(k)}
        if not wanted:
            return {}
        out = {}
        today = self._now().astimezone(timezone.utc).date()
        for m in self.catalogue(refresh=True):
            aid = wanted.get((m.dex, m.symbol))
            if aid and m.mark_px:
                cal = calendar_for("crypto", venue_for_dex(m.dex))
                # On non-session days a trade.xyz market is priced by the venue's internal
                # oracle; the quote is still the venue's price but is labelled as such.
                off = cal.code == "HLXYZ" and not cal.is_session(today)
                out[aid] = {"price": m.mark_px, "oracle": m.oracle_px, "observed_at": m.fetched_at,
                            "day_notional_volume": m.day_notional_volume, "delisted": m.delisted,
                            "pricing": "venue internal oracle (underlying market closed)" if off
                            else "venue mark price"}
        return out

    # -- trader research (public on-chain account data) ------------------------------
    def user_fills(self, address: str, start: datetime, end: datetime) -> list[dict]:
        """Fills of a public Hyperliquid address in [start, end] (read-only)."""
        _check_address(address)
        resp = self._call({"type": "userFillsByTime", "user": address.lower(),
                           "startTime": _ms(start), "endTime": _ms(end), "aggregateByTime": True})
        if not isinstance(resp, list):
            raise ProviderError("unexpected userFillsByTime response")
        return resp

    def _call(self, body: dict):
        self.requests += 1
        try:
            return self._post(body)
        except ProviderUnavailable:
            raise


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _check_address(address: str) -> None:
    import re

    if not isinstance(address, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise ProviderError("expected a 0x-prefixed 40-hex-digit address")
