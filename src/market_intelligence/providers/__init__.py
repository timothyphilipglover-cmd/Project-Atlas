from .base import (
    MarketDataProvider,
    ProviderError,
    ProviderInfo,
    ProviderUnavailable,
    TransientProviderError,
)
from .fixture import FIXTURE_START, FixtureProvider
from .legend import LegendProvider

REGISTERED = {"fixture": FixtureProvider, "legend": LegendProvider}


def get_provider(name: str):
    try:
        return REGISTERED[name]()
    except KeyError:
        raise ProviderUnavailable(f"unknown provider {name!r}") from None


__all__ = [
    "FIXTURE_START", "FixtureProvider", "LegendProvider", "MarketDataProvider", "ProviderError",
    "ProviderInfo", "ProviderUnavailable", "REGISTERED", "TransientProviderError", "get_provider",
]
