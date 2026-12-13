# Atlas guide

Atlas is the market-research app built on this repository. It monitors two groups of
instruments, produces deterministic research states for horizons 1–5, and tells you when a
validated BUY or SELL appears. **Research / simulation only:** no trading, no orders, no
copy-trading and no execution credentials anywhere in the code.

## 1. The two groups (50 instruments)

| Group | Size | Who decides | Where |
|---|---|---|---|
| Personal watchlist | 40 | the owner, from the list in `info/ATLAS_DIRECTIVE.md` | Markets › PERSONAL WATCHLIST — 40 |
| Atlas discovered | 10 | Atlas's documented rules, applied only with the owner's approval or standing auto-management setting | Markets › ATLAS DISCOVERED — 10 |

The repository and SQL triggers enforce the caps: 40 personal, 10 Atlas, 50 in total.
Personal instruments are never touched by Atlas. Every change is recorded with its actor,
time and reason.

### Personal allocation workflow

```sh
bin/atlas allocation resolve            # match the owner list to live Hyperliquid markets (+ CoinGecko name checks)
bin/atlas allocation show               # status, evidence and the questions for you
bin/atlas allocation choose MSRT xyz:MSTR   # decide an entry (confirmed at once)
bin/atlas allocation remove AMIS        # drop an entry (kept as 'removed', visible)
bin/atlas allocation confirm --approve  # put every resolved proposal on the watchlist
```

The same actions are in Settings › Personal allocation. Resolution rules:
- A ticker resolves to the most liquid live market whose identity is verified. The main
  dex is preferred for crypto, and trade.xyz for stocks, ETFs, indices and commodities.
  Other listings are kept as alternatives.
- Names are checked against CoinGecko. SOLANA is an alias of SOL: the instrument is counted
  once, and you are asked to confirm.
- Nothing is dropped silently. Entries with no live match are `unresolved` or
  `unsupported` and wait for your decision, with suggestions.
- Markets suggested for an undecided entry are reserved: Atlas discovery will not take them.

### Atlas selection rules (rules version `sel-2`)

The full text is in `src/market_intelligence/atlas/selection.py`. In short:
1. **Universe:** live Hyperliquid markets with a research-usable identity (main-dex crypto,
   and trade.xyz markets with a verified identity). It excludes your instruments, other
   listings of the same tickers, and reserved suggestions.
2. **Liquidity gate:** 24h volume ≥ $5M and open interest ≥ $2M. The 40 most liquid go on.
3. **Data gate:** at least 120 daily bars, no missing session in the last 120 on the
   instrument's own calendar, and under 5% zero-volume days.
4. **Score:** a weighted sum of within-run percentiles. Weights: liquidity 15%, data quality
   10%, relative strength 15%, momentum 15%, trend quality 15%, volatility fit 10%,
   statistical opportunity 10%, forecast history 10%. Forecast history counts only with
   at least 60 resolved forecasts. No single factor decides.
5. **Turnover control:** an incumbent stays at least 7 days and is replaced only by a
   challenger at least 0.15 better. At most 2 replacements per run. If fewer than 10 are
   eligible, the run says so and nothing is invented.

Each decision stores its reason, naming the strongest and weakest components, plus every
component value. See Intelligence › Atlas selection, `bin/atlas atlas show`, and
`bin/atlas atlas history`.

```sh
bin/atlas atlas select                 # run discovery now (about 2 minutes: requests are spaced to respect rate limits)
bin/atlas atlas apply RUN_ID --approve # apply a proposal to the Atlas group
bin/atlas atlas reject RUN_ID
bin/atlas atlas auto on|off            # let the background service apply each daily run (Atlas group only)
```

## 2. Research states

| You see | Internal state | Meaning |
|---|---|---|
| ▲ **BUY** (green) | STRONG_BUY | The active model's direction is up and it passed a **validated gate**: a promoted model, a calibrated probability at or above the gate the approver declared, and enough independent supporting evidence. |
| ▼ **SELL** (red) | STRONG_SELL | The same test, downward. With a simulated position open this means "exit simulated position"; otherwise it is a bearish research view. |
| ◆ HOLD (grey) | HOLD | You hold a simulated position, and the evidence neither validates an exit nor a stronger view. |
| ○ NO ACTION (grey) | NO_ACTION | The data passed eligibility checks, but the evidence or model gate does not support a validated signal. |
| ○ INSUFFICIENT DATA (grey) | INSUFFICIENT_DATA | Required observations are missing, synthetic, stale, critically incomplete, calendar-unverified or lack critical features. No directional forecast is actionable. |

- Colour is used only for validated BUY/SELL. An unvalidated lean is shown as a grey ▲/▼
  and is not a signal. A glyph and a word always accompany the colour.
- **NOT CALIBRATED** means the model's probability has not been calibrated out of sample.
  No number is shown then, and BUY/SELL cannot occur.
- **INSUFFICIENT DATA** is distinct from NO ACTION and takes priority when the input data
  itself is not suitable for genuine analysis. Fixture rows remain visible as synthetic
  demonstrations but cannot produce an actionable direction or alert. Existing historical
  forecasts are labelled `LEGACY` for this new data-eligibility decision rather than being
  silently reclassified from incomplete old provenance.
- Overview ranks only current, complete, non-synthetic forecasts with six equally weighted,
  disclosed components: trend strength, momentum, technical agreement, forecast-range
  uncertainty, local reward/risk and data reliability. The relative score is a sorting aid,
  not a probability, confidence estimate or recommendation. Legacy and ineligible rows are
  excluded rather than presented as current opportunities.
- Horizons: h1–h5 are 1–5 UTC days for crypto, and 1–5 sessions for trade.xyz markets and
  stocks. Each forecast states its exact scoring session and deadline.
- Forecasts are immutable. Corrections are new linked revisions, and every forecast is
  scored on its stated endpoint (Performance).

**Why everything shows NO ACTION today.** No model has been promoted. On the live
Hyperliquid data (2026-12-12), the logistic model's walk-forward accuracy was below the
simplest baseline: h1 50.1% against 53.0%, h5 54.8% against 60.4%. The promotion check
therefore refuses it. That is the system working as intended. BUY/SELL will appear only
after a model beats its baselines out of sample and the owner promotes it with a declared
gate:

```sh
bin/atlas evaluate run --class crypto --horizon 1 --validated
bin/atlas models promote logistic_crypto VERSION            # dry run: lists blockers
bin/atlas models promote logistic_crypto VERSION --approve --approved-by NAME \
    --gate-min-probability 0.6 --gate-min-groups 2           # only if nothing blocks
```

## 3. Notifications

- Native macOS notifications are sent **only** for validated BUY/SELL. Each one carries the
  asset, state, horizon, reference price and source, calibrated probability, why, the
  first item of evidence and counter-evidence, data freshness and the disclaimer.
- Never notified: NO ACTION, HOLD (unless `alerts.notify_hold`), stale data, expired
  forecasts, muted assets. Invalidations are kept in the notification centre without a
  banner.
- Deduplicated per asset, horizon, state and forecast. A cooldown applies between repeats of
  an unchanged state (240 min by default), and quiet hours default to 22:00–07:00 local.
- Controls: `bin/atlas alerts on|off` (or Settings), `bin/atlas alerts mute|unmute ASSET_ID`
  (or the asset page), `bin/atlas alerts test`, `bin/atlas alerts permission`.
- Permission: notifications go through `osascript`. If macOS refuses, the attempt is recorded
  and Settings shows "denied" with how to allow it (System Settings › Notifications).
- The bell in the header opens the notification centre, which lists every alert, test and
  invalidation with its delivery result.

## 4. Data and freshness

- Prices: Hyperliquid public Info API (`docs/providers/hyperliquid.md`). Quotes are labelled
  live (< 20 min), delayed (< 6 h), stale or unavailable. Research uses completed daily
  bars only.
- trade.xyz stock, ETF, index and commodity perps are labelled by what they reference
  (Markets › Type, and Tracks on the asset page). Outside the underlying's hours their
  price comes from the venue's internal oracle, and the quote badge says so.
- Calendars: `docs/calendars.md` (HLXYZ = UTC weekdays without NYSE holidays).
- Each analysis records its provider, data status, freshness, analysis time and eligibility
  reason. Missing or unavailable inputs, stale/incomplete series, synthetic bars, unverified
  calendars and critical feature gaps yield INSUFFICIENT DATA. Review the asset page for its
  latest stored bars and provider freshness; the Overview's service status reflects the
  actual service lock, not merely the pause setting.

## 5. Analysis and model workflow

```sh
bin/atlas analyze
bin/atlas evaluate run --class stock --horizon 1 --validated
bin/atlas evaluate run --class crypto --horizon 1 --validated
bin/atlas evaluate results --limit 40
bin/atlas models list
bin/atlas models promote logistic_stock VERSION  # dry-run review; never promotes
```

Analysis uses the instrument's classification and calendar for peer groups and volatility
annualisation. Technical feature groups are included in the decision evidence; quantitative
research can corroborate or veto a conflicting direction. Model evaluation uses expanding
walk-forward folds, purging by label time, validation-only calibration and held-out tests.
Evaluation creates a candidate only. Promotion remains a separate explicit, human-approved
step and is blocked unless the stored dataset and model satisfy the existing checks. No model
is promoted automatically. For a live research workflow, configure a permitted provider and
confirm its terms and data coverage first; this repository does not treat fixtures as market
history.

## 6. Selected-trader research

```sh
bin/atlas traders fetch 0xADDRESS --name LABEL [--days 180]
```

This reads that address's public Hyperliquid fills (at most the latest 10,000) and rebuilds
round-trip trades. The study is descriptive: holding times, long/short share, preferred
assets and return distribution. Nothing is ranked, copied or traded, and derived features
stay inactive until independently validated. Legend itself is not accessed: its terms
forbid automated access (`docs/providers/legend.md` §8).
