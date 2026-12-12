"""Legend adapter — INACTIVE (verified 2026-12-12; docs/providers/legend.md).

Legend (legend.trade, Many Labs Inc) is a social and copy-trading front end that
executes on Hyperliquid. Its only documented API is an account-scoped Trading API (order
placement on by default; read-only keys optional) with no market-data, leaderboard or
profile endpoints, and its Terms prohibit bots, scripts, scraping and data-mining without
written consent. Atlas therefore never calls Legend: this adapter defines the contract and
refuses every request. It never guesses endpoints, scrapes, or asks for credentials.

Trader research uses the same on-chain activity directly from Hyperliquid's public Info
API for 0x addresses the owner selects (research/traders + providers/hyperliquid), and
permitted exports can still come in through the manual CSV import with provenance.
"""

from __future__ import annotations

from datetime import date

from ..registry import AssetKey
from .base import ProviderInfo, ProviderUnavailable

REASON = (
    "Legend has no public data API and its Terms prohibit automated access without written "
    "consent; adapter inactive. Selected traders are researched from Hyperliquid public data."
)


class LegendProvider:
    name = "legend"

    def info(self) -> ProviderInfo:
        return ProviderInfo("legend", "unverified", "historical", False, REASON)

    def supports(self, key: AssetKey) -> bool:
        return False

    def history(self, key: AssetKey, start: date, end: date) -> list[dict]:
        raise ProviderUnavailable(REASON)

    def latest(self, key: AssetKey, as_of: date) -> dict | None:
        raise ProviderUnavailable(REASON)

    def metadata(self, key: AssetKey) -> dict:
        raise ProviderUnavailable(REASON)
