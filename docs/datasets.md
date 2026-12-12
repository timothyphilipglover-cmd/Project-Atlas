# Datasets: what is stored, where it came from, what it can support

This app is research and paper simulation only. Nothing here demonstrates market skill.
This page explains how stored price data is described, checked and (when you supply it)
adjusted, so you can tell which results rest on data that deserves trust.

## Why no real historical dataset is bundled

No data source was found with verified redistribution or storage permission for this use
(see `docs/providers/decision-record-2026-12-12.md`). The fixtures are synthetic
(`source=fixture`): seeded, deterministic and not market prices. Real history enters only
when you supply a file you are allowed to store.

## The dataset manifest

```sh
bin/mi data manifest [--asset ID ...] [--out FILE]
```

The manifest has one entry per stored series (an asset from one provider). It shows source,
data status, adjustment basis, coverage (first and last date, bars, expected and missing
sessions, calendar days that could not be verified), source files (name, sha256, size, export
date), correction count, corporate-action coverage, point-in-time suitability, warnings, and
eligibility for validated evaluation. `--out` writes the full JSON (sorted keys, indented).
Assets with no stored bars are listed as unavailable.

**The digest.** It identifies the content and provenance of the data: prices and their raw
hashes, adjustment basis, data status, corrections, the sha256 of source files, and the
declared corporate actions and their coverage. It deliberately excludes ingestion times, row
and run ids, file names and `generated_at`. The same file imported into two different
databases at different times therefore gives the same digest, and one changed price gives a
different one. Evaluation runs record the digest of the data they used. The digest says the
data is the same; it says nothing about whether the data is correct.

### Data status

| Status | Meaning |
| --- | --- |
| synthetic | Fixture data made up by the app. Not market prices. |
| historical | Real history you imported from a file. Never presented as live. |
| delayed | Data from a source that delivers with a delay. |
| live | Data from a real-time source. No such source is enabled in this build. |
| unavailable | An asset on the watchlist with no stored bars. |

A series that somehow holds more than one status is labelled `mixed` and is blocked.

## Eligibility for validated evaluation

A series is eligible only if it has no blockers. The blockers are:

- synthetic fixture data;
- mixed data status;
- mixed adjustment basis;
- unadjusted stock prices with no declared corporate-action record covering the series'
  first to last date (see below);
- provider-adjusted stock prices assembled from more than one export (each export may be
  adjusted to a different date);
- provider-adjusted history that changed between deliveries (corrections were recorded).

```sh
bin/mi evaluate run --class stock --horizon 1 --validated
```

`--validated` uses only eligible series and exits 11 (BLOCKED) if none is eligible. Without
it, the run is exploratory: it uses whatever is stored, records which dataset it used, and
says so. Eligibility removes known data problems. It does not make a result evidence of skill.
Synthetic or blocked series can never support validated evaluation or a claim of skill, and
even an eligible series on a short history proves nothing about the future.

## Adjustment policy

Every price series has one adjustment basis: `none` (as traded), `split`, or
`split_dividend`. The importer never guesses.

- `data import-csv` requires `--adjustment none|split|split_dividend` unless the file has an
  `adjustment` column. If both are given they must agree.
- A series has one basis. Later files must match it; adjusted and unadjusted prices are never
  mixed, on any ingest path.
- Provider-adjusted exports are adjusted as of their export date: a later split or dividend
  changes every earlier price in the provider's history. Import the full history once, from
  one export. Appending a later export to an adjusted series mixes two adjustment dates;
  the manifest blocks it.
- Raw stored bars are never modified. For `none` series, adjusted bars are derived on read from
  the corporate actions you recorded.

## Corporate actions (stocks only)

Nothing is inferred. You supply records, and say which period the file fully covers.

```sh
bin/mi data import-actions FILE --asset ID --source LABEL --permitted \
    --covers-from YYYY-MM-DD --covers-to YYYY-MM-DD
bin/mi data actions ID
```

CSV header: `ex_date,type,ratio,amount,currency,price_factor,description`.

Types: `split`, `stock_dividend`, `cash_dividend`, `spin_off`, `symbol_change`, `other`.

- `ratio` is shares after per share before: 2 for a 2-for-1 split, 0.1 for a 1-for-10
  reverse split. `split` and `stock_dividend` require it.
- `price_factor` multiplies prices before the ex-date to make them comparable with prices
  from the ex-date on. For splits and stock dividends it is 1 / ratio (a 2-for-1 split has
  factor 0.5) and is filled in for you; a contradicting value is refused. For `spin_off` and
  `other` give it only if your source states it.
- `cash_dividend` needs `amount` and `currency` and must not have a price factor.
- `symbol_change` has no price effect and must not have a price factor.
- Dates must lie inside the declared coverage. A type may appear once per ex-date per file.
  An invalid row refuses the whole file, and nothing is stored.

**Declared coverage** is your statement that the file lists every action for the asset in
that period. A file with only the header states "no actions in this period" and is a valid,
useful import. Coverage is what lets the manifest accept an unadjusted stock series: no
declared coverage of the series' dates, no validated evaluation.

**Append-only.** Records and imports are never edited or deleted. If a later file lists the
same type and ex-date with different values, the new record supersedes the old one and both
stay stored. `data actions` marks superseded records. Re-importing an identical file adds
nothing.

**Policy.**
- Splits and stock dividends are applied in derived series and outcomes, and also rescale
  volume. Only actions on or before the last bar used are applied (no look-ahead).
- Cash dividends are not applied. Series and outcomes measure price return, not total return.
- A spin-off or `other` action with no known price factor has an unknown effect, so the
  derived series restarts at the ex-date, and any forecast outcome spanning it is void.
- A jump explained by a recorded action is marked `corporate_action` instead of
  `outlier_return` in derived series, and the quality report stops listing it as a possible
  unrecorded corporate action. The raw bar keeps its original `outlier_return` flag, so the
  quality report still lists it under outliers.

Crypto has no corporate-action model: forks, airdrops and redenominations are not modelled,
and `import-actions` refuses crypto assets.

## Late corrections

If a later delivery disagrees with a stored bar for the same series, the stored bar is kept
and the new values are recorded as an explicit correction beside it. Nothing is overwritten.
Corrections show in the manifest and the quality report. A series that is provider-adjusted
and shows corrections is blocked, because its history is being restated. Bars from a different
provider are a separate series, not corrections.

## Point-in-time labelling

A series is labelled suitable for point-in-time claims only if every bar was stored within 36
hours of its observation time (the session close). First-received values are kept, and later
revisions are recorded separately. Data that was backfilled from a file after the fact has an
unknown publication and revision history, so it is not suitable, and the manifest says how
many bars were loaded late. Synthetic data is never suitable. Most manual history imports are
backfills.

## Quality report

```sh
bin/mi data quality [--asset ID ...]
```

Read-only, on raw stored bars. Problems are reported, never repaired or filled. Per series:

- **gaps**: confirmed sessions between first and last bar with no bar (count and first dates);
- **unverified days**: days outside the verified calendar, where gaps are not assessed;
- **duplicate rejections**: conflicting duplicate rows rejected at import;
- **corrections**: dates where a later delivery disagreed, with stored and corrected close;
- **stale**: sessions behind the latest completed session, and bars identical to the one before;
- **suspicious**: outlier returns, zero-volume bars, and possible corporate actions (a
  close-to-close jump near a common split ratio on an unadjusted stock series with no recorded
  action, with the implied ratio);
- **rejections**: ingest rejection reasons with counts.

## Forecast endpoints and missing data

An outcome is scored on its exact endpoint bar. Nothing is forward-filled: an absent endpoint
bar is `missing` when later data exists, `expired` when no data arrived within the grace
period, and `void` when a corporate action with an unknown price factor falls inside the
forecast window. None of these is scored.

## Crypto venues and quote currencies

Venue and quote currency are part of the asset id (`crypto:COINBASE:BTC:USD`). A series never
mixes venues or quotes. There is no FX or stablecoin conversion: USDT is not USD, and BTC
priced in USDT is a different asset from BTC priced in USD. Crypto sessions are UTC days,
dated by the candle's start and observed at the next 00:00 UTC (a file labelled by close time
would be a day late, never early).

## Supplying authorised data, step by step

Use only data you are allowed to store. Labels naming Legend or Coinbase are refused.

```sh
bin/mi asset add stock XNAS AAPL USD --approve            # the asset must be on the watchlist
bin/mi data inspect-csv prices.csv --asset stock:XNAS:AAPL:USD     # dry run, stores nothing
bin/mi data import-csv prices.csv --asset stock:XNAS:AAPL:USD \
    --source "my broker export" --permitted --adjustment none --exported-on 2026-12-01
bin/mi data import-actions actions.csv --asset stock:XNAS:AAPL:USD \
    --source "my broker export" --permitted --covers-from 2020-01-01 --covers-to 2026-12-01
bin/mi data actions stock:XNAS:AAPL:USD
bin/mi data quality --asset stock:XNAS:AAPL:USD
bin/mi data manifest --asset stock:XNAS:AAPL:USD --out manifest.json
bin/mi evaluate run --class stock --horizon 1 --validated
```

1. Prices: `date,open,high,low,close,volume[,adjustment]`, daily, UTF-8. Declare the basis.
2. Use one source per asset; a different `--source` for the same asset is refused.
3. Check `data quality` and `data manifest`. Read the blockers and warnings.
4. Run a validated evaluation only when the manifest says eligible.

## Validated and exploratory evaluation

Exploratory (the default) runs on whatever is stored, including synthetic fixtures, and is
labelled as such. Validated (`--validated`) refuses to run unless the data passes the
eligibility rules above. Both are historical walk-forward tests against baselines. Neither
shows that the app can predict markets, and neither is evidence for real-money decisions.
No profitability or predictive claim is made anywhere in this project.
