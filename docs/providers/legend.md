# Provider note: "Legend"

Retrieved: 2026-12-12. Desk research only: no accounts created, no keys requested, no endpoints called.
Spec context: Legend is the intended primary data source only where the coverage, interfaces and terms allow it, and it is the source of "Legend traders" the user selects for research (spec §§02, 04, 16).

## 1. Candidates named "Legend"

| # | Product | What it is | Fit with spec |
|---|---------|------------|---------------|
| A | **Legend, legend.trade** (ToS operator Many Labs Inc, verified; "Many Legends, Inc." as the App Store developer is UNVERIFIED, from a search summary only) | Social/copy-trading app for perpetuals on Hyperliquid: crypto, stock perps, commodities, FX, indices. Has trader leaderboards. | **Most plausible.** Matches "stocks + crypto" and "Legend traders". |
| B | Legend, legend.xyz | DeFi mobile app (earn/borrow/swap) with a REST API at docs.legend.xyz. An X post says the "product will go offline July 12"; the year and current status are UNVERIFIED. | Weak: no trader histories, no stocks. |
| C | Legend Trading, legendtrading.com | Institutional OTC/RFQ desk and fiat on/off-ramp. Its API endpoints are private and the token comes on request. | Weak: no market-data or trader product. |
| D | Legend AI, legendscanner.com | Swing-trading scanner for stocks and crypto. | Weak: a research tool, not a trader network. Not investigated further. |

Sources: https://www.legend.trade/ · https://docs.legend.trade/ · https://docs.legend.xyz/introduction · https://legendtrading.com/developers · https://legendscanner.com/
**Action for user:** confirm that "Legend" means legend.trade (A). Everything below assumes A.

## 2. Legend (legend.trade): VERIFIED from official sources

- **Identity:** "The social trading platform", built on Hyperliquid. Orders execute on Hyperliquid's order book through builder codes. Clients are web (app.legend.trade), iOS, Android and a Telegram bot. The ToS operator is **Many Labs Inc**, governed by Panama law. https://docs.legend.trade/ · https://www.legend.trade/terms
- **Asset coverage:** every product is a **leveraged perpetual contract**, not a spot share. The docs say "all assets available on Hyperliquid -- major crypto assets, memecoins…". The marketing site lists stock perps (TSLA, NVDA, AAPL, COIN, HOOD, MSTR), commodities, FX and indices through HIP-3 builder Trade[XYZ], trading 24/7. https://docs.legend.trade/trading · https://www.legend.trade/
  - Implication: stock "prices" are perp marks or trades on a crypto venue, not exchange-listed equity OHLCV. They do not meet the spec's "global stocks" requirement for exchange, session or adjustment data.
- **Public documented API: yes, but it is a *Trading API* for your own account only.**
  - Base `https://trading-api.legend.trade/v1`, with an OpenAPI contract at `/v1/openapi.json`. https://docs.legend.trade/api-reference/trading/overview
  - Endpoints: `GET /v1/account`, `/v1/positions`, `/v1/fills`, `/v1/capital/accounts`, plus order, cancel, modify, leverage, margin and TWAP POSTs. https://docs.legend.trade/api-reference/trading/account
  - Fields (account): equity, cash, available_to_trade_estimate, withdrawable, margin_used, and perpetuals/spot rows. Positions and fills are paginated (`limit` 1–100, cursor). Fills "can lag the venue".
  - **There are no documented market-data or candle endpoints and no other-user endpoints.** "Fills are isolated by user, wallet, and network." The WebSocket `wss://trading-api.legend.trade/v1/ws` streams only your own Capital account. https://docs.legend.trade/api-reference/trading/websocket
- **Authentication:** `Authorization: Bearer lg_trade_<64 hex>`. A key is created in Settings → Trading and registered with an EIP-712 wallet signature. It works for the main account on mainnet only, with scopes `trading:read` (read-only possible) and `trading:write`. A user can hold at most 5 active keys, and keys cannot withdraw. https://docs.legend.trade/api-reference/trading/authentication
- **Freshness:** fills are "indexed by Legend and can lag the venue". Venue metadata is cached for 60 s per process. Market-data freshness does not apply because there is no market-data endpoint.
- **Rate limits (mainnet):** 120 req/min per key and user, 240 work units/min (an account read costs 10, positions 4, other reads 2), 4 in-flight requests, and about 15,000 req per 5 min per IP at ingress. Over the limit the API returns `429` with `Retry-After`. https://docs.legend.trade/api-reference/trading/rate-limits
- **Ranks (trader leaderboards):** sortable by profit, average ROI, volume, last activity and copiers, over 24h/7d/30d/all-time. **No export or API is mentioned.** https://docs.legend.trade/ranks
- **Terms (storage/redistribution):** the ToS forbids "automated tools, bots, or scripts to access the Platform without Company's express written consent". It also forbids "scraping or data-mining techniques except as expressly permitted". It forbids "copy, modify, distribute, create derivative works" of Services Materials and allows use "solely for personal or internal business purposes". The only automation exception covers trading through the Capital API. https://www.legend.trade/terms
- **AI connectors (MCP/OAuth)** exist for Claude, ChatGPT and Muse. They act on the user's own account and were not evaluated. https://docs.legend.trade/api-reference/connectors/overview

## 3. NOT FOUND / UNVERIFIED

- NOT FOUND: any Legend endpoint for market data, OHLCV, candles or asset lists.
- NOT FOUND: any API or export for **other traders'** histories, leaderboards or profiles.
- NOT FOUND: any data-licence clause that allows storing or redistributing Legend data in a third-party app.
- UNVERIFIED: `api.legend.trade` (a "Hyperliquid-compatible read API" with `POST /info` and `wss://api.legend.trade/ws`). It appears only on the third-party catalogue apis.io, **not** in docs.legend.trade/llms.txt. Do not use it.
- UNVERIFIED: whether a Legend username maps to a public Hyperliquid address. Docs and marketing say trades are on-chain, but no documented mapping was found.
- UNVERIFIED: whether a personal-account export (CSV) exists in the app UI.

## 4. Adjacent route (not Legend, needs a separate terms review)

Hyperliquid's official info endpoint, `POST https://api.hyperliquid.xyz/info`, documents no auth header:
`candleSnapshot` (1m…1M intervals, "only the most recent 5000 candles"; HIP-3 coins prefixed e.g. `xyz:…`) and
`userFills` / `userFillsByTime` for any 42-char address (at most 2,000 per response, last 10,000 fills only).
The limit is 1,200 weight/min per IP; most info calls weigh 20, plus extra weight per 20 items for fills and per 60 items for candles.
https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint ·
https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits
Caveats: Hyperliquid's own terms for storage and redistribution were **not reviewed** (UNVERIFIED). The history is truncated, which adds selection and incompleteness bias (spec §16). Using it for "Legend traders" would also require the user to supply a public address with consent. Candidate only. Do not integrate before a terms review.

## 5. Conclusion: can the integration be built now?

**No. Ship an inactive adapter contract plus manual CSV import.**
- Market data: Legend documents no market-data API, and its "stocks" are perps. Keep a `LegendMarketDataAdapter` contract with `status=unavailable` and use permitted secondary providers.
- Trader research: no third-party access to other traders' histories is documented, and the ToS bars bots and scraping. Keep trader inputs inactive. Allow **manual CSV import** of a trader history the user is entitled to (e.g. their own fills, or data shared with consent), and record provenance (source, export date, consent note).
- **Blocked:** using the user's own Legend API key (`GET /v1/fills`). A `lg_trade_` key is a private credential for a copy-trading/execution platform, and keys are trading-enabled by default. Spec §02 and CLAUDE.md exclude private trading or execution credentials. This needs an explicit user decision to relax that constraint. If the user approves it: `trading:read` scope only, the adapter rejects keys with `trading:write`, and the key is stored in the Keychain. Until then the permitted routes are user exports through CSV import, or the Hyperliquid route (§4) after a terms review.

## 6. Candidate secondary daily OHLCV sources (candidates, NOT integrated)

| Source | Coverage | Access | Limits / terms |
|--------|----------|--------|----------------|
| Coinbase Exchange public candles, `GET https://api.exchange.coinbase.com/products/{id}/candles` | Crypto spot pairs | No auth in the docs samples. Granularity 86400 gives daily bars. Max 300 candles per request. Rows are `[time, low, high, open, close, volume]`. | Public REST allows 10 req/s per IP, burst 15. "Historical rate data may be incomplete"; do not poll frequently. Coinbase API terms for storage and redistribution: UNVERIFIED. https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles · https://docs.cdp.coinbase.com/exchange/introduction/rate-limits-overview |
| Stooq daily CSV, `https://stooq.com/q/d/l/?s=<sym>&i=d` | Global stocks, indices, FX | Free CSV. Secondary sources disagree on whether a key or CAPTCHA is now required (UNVERIFIED). | Secondary sources report **personal use only**, redistribution with consent only, and an unpublished daily hit limit per IP. The official Stooq terms page was not retrieved, so all of this is UNVERIFIED. Unadjusted prices, no dividends. Treat as a manual-download fallback at most. |

Both need a terms check before any automated use. The fixture/replay adapter stays the default for offline development.

## 7. Recheck (2026-12-12)

`https://docs.legend.trade/llms.txt` (fetched 2026-12-12) lists only Trading API sections
and connectors. It documents no market-data API and no endpoint for other traders'
histories. The conclusion in section 5 stands: the adapter stays **inactive**.

The section 6 candidates were re-reviewed in `docs/providers/decision-record-2026-12-12.md`:
- Coinbase: rejected. Its Market Data Terms bind API use, but the page could not be
  retrieved (HTTP 403), and a reported clause bars model benchmarking or training without
  consent.
- Kraken: rejected. Its terms are unverified, and it returns only the 720 most recent
  daily bars.
- Stooq: manual browser download only. Its terms page was not retrievable, and it
  reportedly allows personal use only.

The manual CSV import was strengthened instead. It refuses a second source for an
existing series and refuses restricted sources, records file provenance (sha256, size,
rows, range, export date), and has a dry-run `mi data inspect-csv`.

## 8. Atlas directive review (2026-12-12): Legend stays read-only reference, adapter inactive

Re-read on 2026-12-12 (www.legend.trade/terms "Last Updated: November 28, 2026",
docs.legend.trade, the Trading API OpenAPI file at trading-api.legend.trade/v1/openapi.json):

- Legend is a social and copy-trading front end that executes on Hyperliquid. Its
  leaderboards rank Legend users by their on-chain Hyperliquid activity, and its markets
  include trade.xyz's `xyz:` markets.
- Its only API is still the account-scoped Trading API. Every data path needs a
  `tradingKey`. There are no market-data, leaderboard or other-user endpoints.
- Its terms prohibit "automated tools, bots, or scripts … without Company's express written
  consent" and "scraping or data-mining". The only automation carve-out is for trading
  through the Capital API, which Atlas will never use.
- Its trading features are closed to restricted persons, including anyone in the United
  States.

What Atlas does instead:
- **Market data** comes from Hyperliquid's public Info API (`docs/providers/hyperliquid.md`).
  These are the same markets Legend shows.
- **Selected-trader research:** the owner supplies a public Hyperliquid address, for
  example one a Legend trader has published, and runs
  `bin/atlas traders fetch 0x… --name LABEL`. That reads the address's fills from
  Hyperliquid's public data. Nothing is read from Legend, and nothing is copied, ranked
  or traded. Derived features stay inactive until independently validated.
- The `legend` adapter remains registered as `unverified` and disabled. It has no network
  code and no key handling.
