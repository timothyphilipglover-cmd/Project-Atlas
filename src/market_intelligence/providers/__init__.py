from .base import (
    MarketDataProvider,
    ProviderError,
    ProviderInfo,
    ProviderUnavailable,
    TransientProviderError,
)
from .fixture import FIXTURE_START, FixtureProvider
from .hyperliquid import HyperliquidProvider
from .legend import LegendProvider
from .tiingo import TiingoProvider

REGISTERED = {"hyperliquid": HyperliquidProvider, "tiingo": TiingoProvider, "fixture": FixtureProvider,
              "legend": LegendProvider}


def get_provider(name: str):
    try:
        return REGISTERED[name]()
    except KeyError:
        raise ProviderUnavailable(f"unknown provider {name!r}") from None


def provider_for(key, source: str, enabled, instances: dict | None = None):
    """The first enabled provider that serves this asset, or None.

    The synthetic fixture provider serves ONLY fixture (demo) assets, and a real asset is
    never served synthetic data as a fallback: if its real provider is unavailable the
    asset is reported unavailable instead.
    """
    instances = instances if instances is not None else {}
    for name in enabled:
        if name == "fixture" and source != "fixture":
            continue
        if source == "fixture" and name != "fixture":
            continue
        if name not in instances:
            instances[name] = get_provider(name)
        prov = instances[name]
        if prov.supports(key):
            return prov
    return None


__all__ = [
    "FIXTURE_START", "FixtureProvider", "HyperliquidProvider", "LegendProvider", "TiingoProvider", "provider_for", "MarketDataProvider", "ProviderError",
    "ProviderInfo", "ProviderUnavailable", "REGISTERED", "TransientProviderError", "get_provider",
]
