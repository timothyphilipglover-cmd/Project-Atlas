"""Stable asset identifiers and symbol validation.

asset_id = "<asset_class>:<VENUE>:<SYMBOL>:<QUOTE>", e.g.
    stock:XNAS:AAPL:USD     crypto:BINANCE:BTC:USDT

The same symbol on a different venue or in a different quote currency is a
distinct asset; quote currencies and venues are never silently mixed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..errors import InvalidAssetError

ASSET_CLASSES = ("stock", "crypto")

_STOCK_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")  # AAPL, BRK.B, BF-B, 7203
_CRYPTO_SYMBOL = re.compile(r"^[A-Z0-9]{2,12}$")  # BTC, ETH, 1INCH
_VENUE = re.compile(r"^[A-Z0-9]{2,12}$")  # MIC code (XNAS) or exchange name (COINBASE)
_STOCK_QUOTE = re.compile(r"^[A-Z]{3}$")  # ISO 4217
_CRYPTO_QUOTE = re.compile(r"^[A-Z0-9]{3,5}$")  # USD, USDT, USDC, BTC
_NAME_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f]")


def _clean(field: str, value: object) -> str:
    if not isinstance(value, str):
        raise InvalidAssetError(field, value, "must be text")
    cleaned = value.strip().upper()
    if not cleaned:
        raise InvalidAssetError(field, value, "must not be blank")
    return cleaned


@dataclass(frozen=True, order=True)
class AssetKey:
    asset_class: str
    venue: str
    symbol: str
    quote_currency: str

    @property
    def asset_id(self) -> str:
        return f"{self.asset_class}:{self.venue}:{self.symbol}:{self.quote_currency}"

    @classmethod
    def parse(cls, asset_class: str, venue: str, symbol: str, quote_currency: str) -> "AssetKey":
        klass = _clean("asset_class", asset_class).lower()
        if klass not in ASSET_CLASSES:
            raise InvalidAssetError("asset_class", asset_class, f"must be one of {ASSET_CLASSES}")

        sym = _clean("symbol", symbol)
        sym_re = _STOCK_SYMBOL if klass == "stock" else _CRYPTO_SYMBOL
        if not sym_re.match(sym):
            raise InvalidAssetError("symbol", symbol, f"not a valid {klass} symbol ({sym_re.pattern})")

        ven = _clean("venue", venue)
        if not _VENUE.match(ven):
            raise InvalidAssetError("venue", venue, f"must match {_VENUE.pattern}")

        quote = _clean("quote_currency", quote_currency)
        quote_re = _STOCK_QUOTE if klass == "stock" else _CRYPTO_QUOTE
        if not quote_re.match(quote):
            raise InvalidAssetError(
                "quote_currency", quote_currency, f"not a valid {klass} quote ({quote_re.pattern})"
            )
        return cls(klass, ven, sym, quote)

    @classmethod
    def from_id(cls, asset_id: str) -> "AssetKey":
        if not isinstance(asset_id, str):
            raise InvalidAssetError("asset_id", asset_id, "must be text")
        parts = asset_id.strip().split(":")
        if len(parts) != 4:
            raise InvalidAssetError(
                "asset_id", asset_id, "expected asset_class:VENUE:SYMBOL:QUOTE"
            )
        return cls.parse(*parts)


def validate_name(name: str | None) -> str | None:
    if name is None:
        return None
    if not isinstance(name, str):
        raise InvalidAssetError("name", name, "must be text")
    cleaned = name.strip()
    if not cleaned:
        return None
    if len(cleaned) > 120 or _NAME_FORBIDDEN.search(cleaned):
        raise InvalidAssetError("name", name, "max 120 printable characters")
    return cleaned


def validate_provider_symbol(provider: str, provider_symbol: str) -> tuple[str, str]:
    if not isinstance(provider, str) or not re.match(r"^[a-z][a-z0-9_]{1,31}$", provider):
        raise InvalidAssetError("provider", provider, "lowercase identifier expected")
    if not isinstance(provider_symbol, str) or not re.match(
        r"^[A-Za-z0-9.\-_/:]{1,40}$", provider_symbol.strip()
    ):
        raise InvalidAssetError("provider_symbol", provider_symbol, "invalid provider symbol")
    return provider, provider_symbol.strip()
