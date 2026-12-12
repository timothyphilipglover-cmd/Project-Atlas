# Provider: Hyperliquid public Info API (active)

Reviewed 2026-12-12. Adapter: `src/market_intelligence/providers/hyperliquid.py`. Enabled by
default (`providers.enabled = ["hyperliquid", "fixture"]`). Read-only: no account, no key, no
wallet, no order endpoint is referenced anywhere in the code.

## What Atlas uses

| Request (`POST https://api.hyperliquid.xyz/info`) | Used for | Weight |
|---|---|---|
| `perpDexs` | list of builder-deployed (HIP-3) dexes | 20 |
| `metaAndAssetCtxs` (per dex) | market catalogue, marks, 24h volume, open interest, delisted flag | 20 |
| `candleSnapshot` interval `1d` | completed daily bars (history and incremental ingest) | 20 + 1 per 60 bars |
| `userFillsByTime` | trader research for an address the owner supplies | 20 + 1 per 20 fills |

- Limit: 1200 weight per minute per IP (official rate-limit page). Atlas spaces discovery
  history requests 2 s apart (`selection.HISTORY_SPACING_S`), keeping a full discovery run
  near 800 weight/min. A daily ingest of 50 instruments is about 1,000 weight spread over
  the service's batches.
- `candleSnapshot` returns only the most recent 5000 candles per interval. For daily bars
  that is far more than the history Atlas needs.
- `userFillsByTime` returns at most 2000 fills per call and only the 10,000 most recent
  fills of an address. Imports report `truncated` when that cap is reached; positions
  opened before the window are flagged `opened_before_window` and have no entry price.

## Identifiers

- Main-dex perpetuals: `crypto:HYPERLIQUID:<COIN>:USDC` (e.g. `crypto:HYPERLIQUID:BTC:USDC`).
- HIP-3 markets: `crypto:HL<DEX>:<SYMBOL>:USDC`, provider symbol `<dex>:<SYMBOL>`
  (e.g. `crypto:HLXYZ:NVDA:USDC` ↔ `xyz:NVDA`). Venues and quote currencies are never mixed.
- Every asset records `instrument_type` (crypto_perp, equity_perp, etf_perp, index_perp,
  commodity_perp, fx_perp, pre_ipo_perp) and `underlying`.

## What a trade.xyz price is

trade.xyz (dex `xyz`) markets are perpetual contracts that *reference* a stock, ETF, index or
commodity. They are not the listed security. Identities come from trade.xyz's own
specification index, snapshotted into `atlas/data/tradexyz_markets.json` by
`scripts/update_tradexyz_identities.py` (126 markets on 2026-12-12). Each identity carries its
source URL and status (`verified` from the spec, `inferred` otherwise).

- Inside the underlying's hours the oracle follows the external market. Outside them it
  is the venue's internal 30-minute EMA, and trading continues. Atlas labels those quotes
  "venue internal oracle (underlying market closed)".
- Daily bars for `HLXYZ` use the HLXYZ calendar: UTC days, weekdays only, NYSE holidays
  excluded (verified 2024–2028). Weekend and holiday candles, priced by the internal
  oracle, are dropped and never stored. Horizons for these markets count sessions, not 24h
  periods.
- Pre-IPO markets: ANT and SPCX are "Converted" to listed-stock perps per trade.xyz. The IPOs
  were not confirmed outside trade.xyz's docs.

## Freshness labels

| Label | Meaning |
|---|---|
| live | mark observed within 20 minutes |
| delayed | within 6 hours |
| stale | older than 6 hours |
| unavailable | no quote stored |

Research uses completed daily bars only; quotes are display data.

## Terms (read 2026-12-12)

- The Hyperliquid Terms of Use (last updated 2026-06-15) cover the website "Interface" at
  app.hyperliquid.xyz. They say the Interface "is not the exclusive means of accessing
  Hyperliquid". They contain no clause about the `/info` API, licensing of market data or
  storing it. The docs invite users to "record additional historical data sets yourself".
- **Restricted persons:** the Interface is not available to persons in the United States or
  Ontario, or to sanctioned jurisdictions. Whether that extends to read-only API use is not
  stated. **The owner must decide whether this restriction applies to them** before relying
  on this provider. Atlas never trades, and it reads only public data.
- "Automated or high-frequency abuses" (bots that exceed reasonable usage or bypass rate
  limits) are prohibited. Atlas stays inside the documented limits and backs off on errors.

Sources: hyperliquid.gitbook.io/hyperliquid-docs (info-endpoint, perpetuals, rate limits,
asset ids, HIP-3, historical data) and app.hyperliquid.xyz/terms; docs.trade.xyz
specification and pre-IPO indexes.
