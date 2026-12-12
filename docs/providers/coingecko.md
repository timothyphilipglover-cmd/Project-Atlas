# Provider: CoinGecko (name checks only)

Reviewed 2026-12-12. Module: `src/market_intelligence/providers/coingecko.py`.

Atlas calls CoinGecko only while resolving the owner's list
(`bin/atlas allocation resolve`, or Settings › "Resolve the list against live metadata"),
to check what a name means. For example, "SOLANA" is the coin with ticker SOL, so the entry
is an alias of SOL, and CoinGecko's "ZETA" is ZetaChain. It uses the keyless public
`/search` endpoint, about one request per unresolved entry. No prices are taken from
CoinGecko and nothing from it is used for research.

- Attribution: CoinGecko's API terms require "Powered by CoinGecko" / "Data provided by
  CoinGecko". The Settings page shows "data provided by CoinGecko" wherever a name check
  was used.
- Caching: the terms say any cache must be refreshed at least every 24 hours. Atlas
  stores only the result of a name check as evidence on the allocation row, with its date.
  It does not keep a CoinGecko data cache.
- Keyless limits are per IP and unpublished. The Demo plan (100 calls/min, attribution
  required) is not needed for this use.
- `--no-name-lookup` skips CoinGecko entirely. Entries that need a name check then stay
  "unresolved" for the owner to decide.
