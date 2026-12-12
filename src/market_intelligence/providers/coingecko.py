"""CoinGecko public API, used for METADATA ONLY: confirming that a coin name (e.g.
"Solana") refers to a ticker (SOL) when the owner's list uses the name. No prices are
taken from it. Keyless public endpoint; results are attributed to CoinGecko wherever they
are shown. Terms: docs/providers/coingecko.md.
"""

from __future__ import annotations

from urllib.parse import quote

from .http import request_json

SEARCH_URL = "https://api.coingecko.com/api/v3/search"


def search_names(query: str, transport=None) -> list[dict]:
    get = transport or (lambda url: request_json(url, timeout=15.0))
    data = get(f"{SEARCH_URL}?query={quote(query)}")
    coins = data.get("coins") if isinstance(data, dict) else None
    out = []
    for c in coins or []:
        if isinstance(c, dict) and isinstance(c.get("symbol"), str) and isinstance(c.get("name"), str):
            out.append({"id": str(c.get("id"))[:80], "symbol": c["symbol"][:20], "name": c["name"][:80],
                        "market_cap_rank": c.get("market_cap_rank"), "source": "CoinGecko /search"})
    return out[:10]
