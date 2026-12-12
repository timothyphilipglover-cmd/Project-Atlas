# Provider decision record: historical market data (2026-12-12)

**Decision.** Implement **no network adapter**. Legend stays inactive. The supported route
for real historical data is the **manual CSV import**, strengthened in this milestone:
- a source-mixing guard and restricted-source refusals
- file provenance (sha256)
- dry-run inspection
- a documented crypto date convention

The fixture adapter remains the offline default.

**Why.** The task rule is: "if terms or access cannot be verified, retain the inactive
adapter and improve manual CSV import". No candidate passed it.
- **Coinbase:** its terms could not be read in full. The parts that could be read forbid
  using the data to train or validate machine-learning models, and this application does
  exactly that (`mi evaluate run`, outcome scoring, model promotion).
- **Kraken:** its usage terms could not be verified.
- **Stooq:** automated access is gated by a CAPTCHA and a browser check, which must not
  be bypassed.
- **Legend:** still documents no market-data endpoint.

No request was sent to any data endpoint. That includes a smoke test: calling an endpoint
is itself use under the provider's terms. No account was created and no key was requested.

Evidence labels:
- **VERIFIED:** read on the official page during this review.
- **REPORTED:** from a search-engine excerpt or a third party.
- **NOT RETRIEVABLE:** the official page returned 403 or an empty page to an automated fetch.

## 1. Candidates

### 1.1 Legend (legend.trade): stays inactive
- VERIFIED. The documentation index lists only "Trading API", "Authentication and API keys",
  "API key actions", "Orders", "Account, positions, and fills", "Capital WebSocket",
  "Leverage, margin, and TWAPs", "Rate limits", "Errors and idempotency", plus AI
  connectors.
  - It lists no market-data, candle or asset-list API.
  - It lists no API for other traders, leaderboards or exports.
  - Source: https://docs.legend.trade/llms.txt
- The earlier review (docs/providers/legend.md) still holds: the ToS forbids bots,
  scraping and data mining, and API keys are private, trading-enabled credentials, which
  this project excludes.
- **Coverage, OHLCV fields, adjustments, timestamps, rate limits, cost:** not applicable.
  There is no market-data API. Age and eligibility are governed by the Legend account
  terms, which do not matter here because nothing is used.

### 1.2 Coinbase Exchange public candles: rejected
- **Endpoint (VERIFIED):** `GET https://api.exchange.coinbase.com/products/{product_id}/candles`
  - public (`security: []`)
  - `granularity` in {60, 300, 900, 3600, 21600, 86400}
  - at most 300 candles per request
  - `time` is the bucket start
  - "Historical rate data may be incomplete"; "should not be polled frequently"
  - The docs are inconsistent about the row fields (5 vs 6), and the timestamp unit is
    not stated.
  - Source: https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles
- **Coverage:** crypto spot pairs only, no stocks. OHLCV in one venue's quote currency,
  with no adjustments (crypto spot).
- **Terms binding (VERIFIED):** "By accessing the Exchange Market Data API, you agree to be
  bound by the Market Data Terms of Use."
  https://docs.cdp.coinbase.com/exchange/introduction/welcome
- **Terms text (NOT RETRIEVABLE):** https://www.coinbase.com/legal/market_data returned
  HTTP 403 twice. The text below is REPORTED from search-engine excerpts of that page.
  - Use is "exclusively for you or your entity's personal or research purposes" and may
    not be used to build an application for other end users.
  - Without written consent, no redistribution or display of the data or "Derived Works"
    to third parties.
  - Without written consent, the data may not be used to build indexes or benchmarks,
    or fair-value prices.
  - Without written consent, the data may not be used to "develop, train, fine-tune,
    teach, validate, benchmark, or otherwise improve any artificial intelligence or
    machine learning model".
  - The licence is revocable.
- **Storage/retention, age or eligibility, cost:**
  - No storage, retention or caching clause appeared in the retrieved excerpts.
  - Nothing on age or eligibility either: not stated in retrieved text.
  - No cost is stated for the public endpoint.
- **Why rejected:**
  - The full terms are unverifiable.
  - The reported ML clause conflicts with this application's walk-forward evaluation,
    logistic models and outcome-based validation.
  - Using the source would need Coinbase's written consent, which is the user's call.
- **Rate limit (REPORTED in the earlier review):** 10 req/s per IP for public endpoints.

### 1.3 Kraken public OHLC: rejected
- **Endpoint (VERIFIED):** `GET https://api.kraken.com/0/public/OHLC`
  - no auth
  - `interval` 1440 gives daily bars
  - "Returns up to 720 of the most recent committed entries, plus the current entry"
  - "Older data cannot be retrieved"
  - The last entry is "not-yet-committed"
  - Rows are `[time, open, high, low, close, vwap, volume, count]`; prices are strings
  - Source: https://docs.kraken.com/api/docs/rest-api/get-ohlc-data
- **Coverage:** crypto, plus "tokenized"/"synthetic" pairs; no exchange-listed stocks.
  Daily history is capped at about two years.
- **Terms (NOT RETRIEVABLE / REPORTED):**
  - The current API introduction (https://docs.kraken.com/api/docs/guides/global-intro/)
    has no "Notices" section.
  - A third party quotes a legacy notice: "non-personal commercial use" of public-endpoint
    data needs permission from marketdata@kraken.com.
  - Kraken's Global Terms were not reviewed for market-data clauses.
- **Rate limits:** not stated on the OHLC page.
- **Timestamps and adjustments:** `time` is the first field of each row. Its unit, and
  whether it marks the bucket start or end, were not recorded in this review. Crypto spot
  has no split or dividend adjustments.
- **Cost:** none stated for the public endpoint. **Age/eligibility:** not stated in
  retrieved text.
- **Why rejected:** the usage terms are unverified, and the history is too short for
  evaluation (720 bars).

### 1.4 Stooq daily CSV: manual browser download only
- **URLs:**
  - Per-symbol daily CSV: `https://stooq.com/q/d/l/?s=<symbol>&i=d`
  - Bulk database download page: https://stooq.com/db/h/
  - Terms: https://stooq.com/terms.html
- **Access (REPORTED, several sources, 2026):**
  - CSV download now needs an `apikey` obtained after a CAPTCHA.
  - Scripted requests are refused, because browser JavaScript is verified.
  - There is an unpublished daily hit limit.
  - pandas-datareader removed its Stooq reader in June 2026.
- **Terms (NOT RETRIEVABLE):** https://stooq.com/terms.html rendered empty to the fetcher.
  REPORTED from search excerpts of that page:
  - "Redistribution of data found on the website is not allowed without the consent of
    Stooq."
  - The bulk-download page says "intended solely for personal use".
  - Some licensed index data is for "personal, non-commercial purposes" only.
- **Fields:** Date, Open, High, Low, Close, Volume. This matches the manual importer's
  required columns.
  - Adjustment method: not verified.
  - Timestamps are session dates without times.
- **Coverage:** stocks across many markets, indices, FX and some crypto.
- **Cost:** none stated.
- **Age/eligibility:** not stated in retrieved text.
- **Why manual only:** automating around the CAPTCHA or browser check would bypass access
  controls, which is prohibited here. A user may download files in a browser for personal
  use and import them with `--permitted`. The data must not be redistributed, for example
  in exported dashboards or published files.

## 2. Implemented fallback: manual historical import
Code: `src/market_intelligence/data/manual_import.py`, which wraps `ManualCsvProvider` and
`ingest`. CLI: `mi data import-csv` and `mi data inspect-csv`. There are no network imports.

- **Explicit permission.** Without `--permitted` the import is refused (exit 3) and
  nothing is written.
- **Restricted sources.** A `--source` label naming Legend or Coinbase (whole word,
  case-insensitive) is refused (exit 7) with the reason from section 1.
- **One source per series.** All manual imports share the provider name `manual`, so a
  second origin would silently mix two providers in one time series. A second import for
  the same asset from a different `--source` is refused (exit 7). Stored observations are
  append-only (a database trigger blocks deletes), so the first source stays the series'
  source.
- **Same-source re-import is idempotent.** Each manual import reads the whole file.
  Identical rows count as duplicates. A changed value is rejected as a conflict and the
  original is kept.
- **Provenance per run:** file name, sha256, bytes, rows, first and last date, source
  label, optional `--exported-on` date, and the permission confirmation. The hash and the
  parsed rows come from the same bytes that were read.
- **File limits:** UTF-8 (a spreadsheet byte-order mark is accepted), at most 16 MiB and
  20,000 rows, columns `date,open,high,low,close,volume[,adjustment]`. `#` lines are
  comments. Bad rows are rejected with a reason; good rows in the same file are stored.
- **`mi data inspect-csv FILE --asset ID`** is a dry run that writes nothing. It reports:
  - the file hash and size, row count and date range
  - how many rows are valid, and each row validation would reject, with its reason
  - missing sessions inside the range, against the venue calendar
  - the date convention for the asset class
  - whether another enabled provider (for example `fixture`) already outranks `manual` in
    analysis
  - any existing manual source
  - for an asset not on the watchlist, that `mi asset add … --approve` is needed first
    (informational only; inspect never adds assets)

  No remote catalogue search is offered, because no verified, permitted catalogue exists.
- **Date convention:** each row's date is the session date. For crypto, that is the UTC
  day the candle starts, and its `observed_at` is the next 00:00 UTC. A file labelled by
  close time would therefore be one day late, never early (no look-ahead).
- **Venue integrity (not enforced; the user's responsibility):**
  - Asset ids carry the venue, for example `crypto:COINBASE:BTC:USD`, and venues must
    never be mixed.
  - A file therefore has to contain prices from that same venue and quote currency. The
    importer cannot check this: it sees only numbers and the `--source` label.
  - Consequence: a `COINBASE`-venue asset currently has **no permitted real-data route**.
    Coinbase is a refused source, and a file from another exchange would mix venues. Such
    an asset stays on fixture data unless the user obtains Coinbase's consent, or uses an
    asset id for the venue the file really comes from (still `asset add --approve`).
  - The tests use `COINBASE` ids with synthetic data only.
- **What the dry run does not do:**
  - It does not check the stored rows for duplicates or conflicts.
  - It does not check the source label, because it has none.
  - It parses the whole file. Rows after the last completed session therefore appear as
    rejects, while `import-csv` skips them silently.
  - Likewise, the provenance `first`/`last` dates describe the file. The stored range is
    in `observations`.
- **Unchanged:**
  - Adding assets still requires `mi asset add --approve`, and the combined cap stays at 50.
  - Alerts stay disabled: config rejects `alerts.enabled`.
  - Imported data is labelled `historical`, never live.
  - The fixture provider stays the offline default.

### Evidence (observed 2026-12-12)
- `tests/test_manual_import.py`: 12 tests, all passing.
  - Mutation check: with the mixing guard and the restricted-source check disabled in
    memory, the two tests that cover them failed with `DID NOT RAISE ImportRefused`.
  - The config, partial-batch and crypto-date tests characterise behaviour that already
    existed.
- Full suite: `311 passed` (baseline 299). The loopback-only network test
  (`tests/test_security.py`) is unchanged and passes.
- Isolated smoke test through `bin/mi`, run in a temporary `--data-dir` that was deleted
  afterwards. The input was a 374-row **synthetic** CSV from the fixture generator for
  `stock:XNAS:AAPL:USD`, 2024-01-02 to 2025-06-30, not market prices.
  - `inspect-csv`: 374 valid, 0 rejected, 0 missing sessions (exit 0).
  - Import without `--permitted`: exit 3. With source "legend export": exit 7.
  - Permitted import: 374 inserted (exit 0).
  - Second source "stooq download": refused (exit 7). Same-source re-import: 0 inserted,
    374 duplicate.
  - `data show`: via `manual`, `historical`.
  - `analyze`: 5 forecasts stored.
  - The run's provenance recorded sha256 `2d9d2d1d…`, 23088 bytes, 374 rows and the
    export date.
  - No request was sent to any data endpoint.

## 3. User actions that could change this decision
1. Read https://www.coinbase.com/legal/market_data in a browser. If you want Coinbase data
   in the learning pipeline, obtain Coinbase's written consent. Otherwise it may only be
   used outside model training and validation, which this application does not separate today.
2. Read https://stooq.com/terms.html in a browser to confirm the personal-use terms
   before importing Stooq downloads.
3. Name another source with published, permissive terms (for example an official exchange
   download you are licensed to store), and it can be reviewed with the same checklist.


## Update (Atlas directive, 2026-12-12): Hyperliquid public Info API activated

The Atlas directive asks for a verified, permitted provider with live, delayed, stale and
unavailable labels. The Hyperliquid public Info API was reviewed against the same rule and
is now the default provider (`docs/providers/hyperliquid.md`):

- **Access:** documented, unauthenticated, read-only `POST /info` with published rate limits
  (1200 weight/min per IP). No account, key or wallet is involved.
- **Terms:** the Terms of Use (2026-06-15) cover the app.hyperliquid.xyz Interface. They do
  not restrict the API or storing data, and the docs invite users to record historical
  data themselves. Bots that exceed reasonable use are prohibited; Atlas stays inside the
  limits. **Open item for the owner:** the Interface is not available to US or Ontario
  persons. Whether the owner is covered by that must be decided by the owner.
- **Coverage:** main-dex crypto perpetuals and HIP-3 markets. trade.xyz markets are perps
  that reference stocks, ETFs, indices and commodities. They are labelled as such, priced by
  an internal oracle outside the underlying's hours, and stored on a weekday calendar.
- **CoinGecko** is used only for name checks during allocation resolution, with attribution
  (`docs/providers/coingecko.md`).
- **Tiingo** stays disabled unless the owner states a Power plan, because the free plan
  forbids storage and backtesting (`docs/providers/tiingo.md`).
- **Legend** stays inactive (`docs/providers/legend.md` §8).

Manual CSV import and the fixture adapter are unchanged.
