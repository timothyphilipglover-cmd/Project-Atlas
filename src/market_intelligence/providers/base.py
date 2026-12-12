"""Replaceable market-data provider contract.

Adapters return *raw, untrusted* rows (plain dicts). All validation and
normalisation happens in data.validation, so every provider is held to the same
rules. A provider that is not verified/available raises ProviderUnavailable;
that must never stop other providers or features from running.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from ..registry import AssetKey


class ProviderError(Exception):
    """Permanent provider failure (bad request, unsupported asset...)."""


class TransientProviderError(ProviderError):
    """Retryable failure (timeout, 5xx, rate limited)."""


class ProviderUnavailable(ProviderError):
    """The integration is inactive, unverified or not configured."""


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    state: str  # active | inactive | unverified
    data_status: str  # live | delayed | historical | synthetic
    is_synthetic: bool
    note: str
    min_request_interval_s: float = 0.0


class MarketDataProvider(Protocol):
    name: str

    def info(self) -> ProviderInfo: ...

    def supports(self, key: AssetKey) -> bool: ...

    def history(self, key: AssetKey, start: date, end: date) -> list[dict]:
        """Daily bars with session_date in [start, end]. Keys: session_date (YYYY-MM-DD),
        open, high, low, close, volume, currency, adjustment."""

    def latest(self, key: AssetKey, as_of: date) -> dict | None: ...

    def metadata(self, key: AssetKey) -> dict: ...
