"""Domain errors. Each maps to a distinct CLI exit code (see cli.EXIT)."""

from __future__ import annotations


class MarketIntelligenceError(Exception):
    """Base class for expected, user-facing errors."""


class ConfigError(MarketIntelligenceError, ValueError):
    def __init__(self, field: str, reason: str):
        self.field = field
        self.reason = reason
        super().__init__(f"config error at '{field}': {reason}")


class MigrationError(MarketIntelligenceError):
    pass


class InvalidAssetError(MarketIntelligenceError, ValueError):
    def __init__(self, field: str, value: object, reason: str):
        self.field = field
        self.value = value
        self.reason = reason
        super().__init__(f"invalid {field} {value!r}: {reason}")


class ApprovalRequired(MarketIntelligenceError):
    """Raised when an addition is attempted without explicit user approval."""


class DuplicateAssetError(MarketIntelligenceError):
    pass


class WatchlistLimitError(MarketIntelligenceError):
    pass


class AssetNotFound(MarketIntelligenceError, LookupError):
    pass


class AIUnavailable(MarketIntelligenceError):
    """Optional AI is disabled, unconfigured or unreachable."""


class SimulationError(MarketIntelligenceError):
    """Invalid paper-portfolio operation."""


class FillUnavailable(SimulationError):
    """No eligible bar exists; no price may be invented."""


class InsufficientFunds(SimulationError):
    pass


class DatasetBlocked(MarketIntelligenceError):
    """No stored series is eligible for validated evaluation (see `mi data manifest`)."""
