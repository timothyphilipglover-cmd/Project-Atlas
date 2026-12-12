"""Legend adapter — INACTIVE.

Legend's interfaces, coverage and data terms have not been verified (see
docs/providers/legend.md). Until they are, this adapter only defines the
contract and refuses every request. It never guesses endpoints, scrapes, or
asks for credentials. Users can bring permitted Legend exports through the
manual CSV import instead (providers.manual_csv), with provenance recorded.
"""

from __future__ import annotations

from datetime import date

from ..registry import AssetKey
from .base import ProviderInfo, ProviderUnavailable

REASON = (
    "Legend access, interfaces and storage terms are unverified; adapter inactive. "
    "Use manual CSV import of a permitted export instead."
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
