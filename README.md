# Project Atlas (Market Intelligence)

Local, research-only market analysis for macOS: 40 instruments you choose, 10 that Atlas
discovers under documented rules, deterministic BUY / SELL / HOLD / NO ACTION research
states for horizons 1–5, selective notifications, and a native app window.
**Research / simulation only. Not personalised advice. No real-money execution.**

Everything runs on this Mac. Market data comes from Hyperliquid's public, read-only Info
API (no account and no key). The runtime is Python's standard library plus SQLite;
`pytest` is the only development dependency. Start with `docs/atlas.md`.

## Atlas quick start (MacBook, macOS 13+)

```sh
# 1. Python 3.12 and the virtual environment (one time)
uv venv --python 3.12 .venv && uv pip install --python .venv pytest   # or: python3.12 -m venv .venv
bin/atlas doctor

# 2. Your 40: resolve the owner list against live markets, answer the questions, confirm
bin/atlas allocation resolve
bin/atlas allocation show                 # 41 entries were supplied; 3 need your decision
bin/atlas allocation choose MSRT xyz:MSTR # example decision
bin/atlas allocation confirm --approve

# 3. Data and research
bin/atlas data ingest                     # completed daily bars from Hyperliquid
bin/atlas data quotes                     # latest marks (live / delayed / stale)
bin/atlas analyze                         # horizons 1–5 for every instrument

# 4. Atlas's 10
bin/atlas atlas select                    # proposal with a reason per pick (~2 min)
bin/atlas atlas apply RUN_ID --approve    # or: bin/atlas atlas auto on

# 5. Monitoring and notifications
bin/atlas alerts on                       # validated BUY/SELL only
bin/atlas alerts test                     # check macOS notification permission
bin/atlas service install --approve       # background monitoring at login (LaunchAgent)

# 6. The app
macos/build-app.sh --install              # builds ~/Applications/Atlas.app (needs Xcode command line tools)
open ~/Applications/Atlas.app             # or, without building: bin/atlas ui serve --open
```

The app is a native window (Swift, WKWebView). It starts its own loopback dashboard and
stops it on quit. Background monitoring is the LaunchAgent, so closing the app does not stop
it. Pages: Overview, Markets (PERSONAL WATCHLIST — 40 / ATLAS DISCOVERED — 10, search,
filters, comparison), Intelligence, Performance, Settings, plus the notification centre
(bell). Keyboard: ⌘1–⌘6 pages, ⌘F find an instrument, ⌘R reload.

## Setup

```sh
uv venv --python 3.12 .venv && uv pip install --python .venv pytest   # one time
bin/mi doctor          # macOS, Python, data dir, migrations, watchlist health
```

`bin/atlas` and `bin/mi` are the same program. `bin/mi` works from the project folder; use `bin/mi --data-dir /tmp/mi-scratch ...` to try
things without touching the real data directory
(`~/Library/Application Support/MarketIntelligence`, override with `$MI_DATA_DIR`).
Configuration is `config/config.example.toml` copied to `config/config.toml` (git-ignored);
it is validated strictly and rejects unknown sections and secret-like keys. Credentials do
not belong in it at all — this build has no execution or brokerage features.

## Demo mode (works offline, no provider needed)

```sh
bin/mi fixtures load              # preview the 11 demo assets
bin/mi fixtures load --approve    # add them (additions always need --approve)
bin/mi data ingest                # synthetic seeded history; every row is flagged synthetic
bin/mi analyze                    # 1–5 horizon research records
bin/mi sim init                   # hypothetical paper account, 100,000 starting balance
```

Fixture data is **synthetic demo data, not market prices**. It exercises the whole pipeline
deterministically (planted gaps and optional fault injection included); it is not evidence of
any predictive ability.

## Daily use

```sh
bin/mi asset list | add | remove        # watchlist, max 50 stocks + crypto combined
bin/mi data ingest [--faults]          # fetch/validate/store; rejected rows are reported
bin/mi data status                     # current / stale / incomplete / unavailable per asset
bin/mi calendars                       # exchange calendar coverage, sources, unverified venues
bin/mi data inspect-csv FILE --asset ID   # dry run: rows, rejects, gaps; stores nothing
bin/mi data import-csv FILE --asset ID --source LABEL --permitted --adjustment none|split|split_dividend [--exported-on DATE]
bin/mi data import-actions FILE --asset ID --source LABEL --permitted --covers-from D --covers-to D   # stocks only
bin/mi data actions ASSET_ID           # recorded corporate actions, superseded records, declared coverage
bin/mi data manifest [--asset ID] [--out FILE]   # provenance, coverage, digest, eligibility per series
bin/mi data quality [--asset ID]       # gaps, stale bars, corrections, suspicious jumps, rejections
bin/mi analyze                         # screening + forecasts, stored as-of
bin/mi forecast list --asset stock:XNAS:AAPL:USD
bin/mi outcomes                        # score due forecasts on their exact endpoint
bin/mi evaluate run --class stock --horizon 1   # purged walk-forward vs baselines
#   add --validated to use only manifest-eligible series (exit 11 if none)
bin/mi models list                     # candidates, promotions, rollbacks (manual only)
bin/mi models promote MODEL VERSION    # dry run: criteria checked against the STORED evaluation run
#   add --approve --approved-by NAME [--gate-min-probability P --gate-min-groups N] to promote
bin/mi research run | traders import | ai status
bin/mi sim open|close|summary|history  # paper ledger only
bin/mi ui serve --open [--port 0]      # dashboard at http://127.0.0.1:8765/ (0 = any free port)
```

`mi ui serve` binds to loopback only and refuses requests whose Host or Origin header is not
a loopback address on its port (DNS-rebinding and cross-site protection). Closing the browser
or stopping the UI does **not** stop monitoring; that is the background service's job.

## Background service and alerts (opt-in)

```sh
bin/mi service run            # foreground; Ctrl-C stops it (state is checkpointed)
bin/mi service once           # one tick
bin/mi service status         # health, queues, provider state, last successes
bin/mi service install --approve [--dry-run]   # launch at login (LaunchAgent)
bin/mi service uninstall
bin/mi alerts test            # one visibly-labelled TEST notification
```

Alerts are off until you turn them on (`bin/atlas alerts on` or Settings). When on, a macOS
notification is sent only for a validated BUY/SELL (internally STRONG), with deduplication,
cooldown, quiet hours and per-asset mutes. Invalidations are listed in the notification
centre without a banner; a denied notification
permission is recorded, never fatal. No promise is made about ticks while the Mac is asleep
or off — the service runs one catch-up tick after wake.

## Backup and restore

```sh
bin/mi db backup                     # consistent online backup + sha256 manifest → <data>/backups
bin/mi db verify <file.db>           # integrity, checksum, migration checks — no writes
bin/mi db restore <file.db> --approve   # verifies first, saves a pre-restore copy, then replaces
```

Restore refuses to run while the background service holds its lock and refuses backups whose
schema is newer than this checkout or whose bytes don't match the manifest. Restores are
reversible: the replaced database is kept as `pre-restore-*.db`.

## Tests and benchmarks

```sh
.venv/bin/python -m pytest -o addopts="" -q        # full suite (unit, integration, e2e)
PYTHONPATH=src .venv/bin/python scripts/bench.py   # 50-asset workload measurements
```

Latest measurements are in `docs/benchmarks/` (measurement machine: Apple M4, 16 GB,
macOS 27.2.1). On that machine a full 50-asset tick took ~0.5 s of CPU and peak RSS was
~70 MB. These numbers describe that machine only.

## Providers and integrations

- `hyperliquid` — active by default. Public read-only Info API: main-dex crypto perps and
  trade.xyz perps that reference stocks, ETFs, indices and commodities. Terms, limits,
  identifiers and the US-person caveat are in `docs/providers/hyperliquid.md`.
- `fixture` — active by default; deterministic synthetic demo data, never mixed with real
  data.
- CoinGecko — name checks only while resolving the owner list, with attribution
  (`docs/providers/coingecko.md`).
- Tiingo — optional, off. Its free plan forbids storage and backtesting, so it needs a
  Power plan and a Keychain key (`docs/providers/tiingo.md`).
- Legend — adapter present but **inactive**. Public documentation shows an own-account trading
  API with no market data and terms that disallow bots; nothing is enabled. Selected-trader
  research reads public Hyperliquid fills for an address you supply instead. See
  `docs/providers/legend.md`.
- Manual CSV import — the only route for real history. No network source has verifiable
  terms (`docs/providers/decision-record-2026-12-12.md`). Use a daily OHLCV file you
  downloaded yourself and may store. `--permitted` is required. Legend or Coinbase source
  labels are refused, and so is a second source for an asset that already has manual data.
  Each run records file name, sha256, size, row range, source and export date. Imported
  bars are `historical`, never live. Run `data inspect-csv` first. `--adjustment` is required
  unless the file has an adjustment column. See `docs/datasets.md` for the dataset manifest,
  corporate actions, eligibility for validated evaluation and the quality report.
- OpenBB: DEFER. GS Quant: PARTIALLY REUSE (formula conventions only, no code).
  TradingAgents: REJECT for integration. Reasons are in
  `docs/integrations/oss-evaluation.md`.
- Ollama — optional, off by default, loopback only, bounded queue, budget and timeout.
- Claude — disabled gate in this build; enabling it is a configuration error. Nothing here
  requires Claude or Ollama.

## Limitations

- Signals are research records: uncalibrated probabilities are shown as such, STRONG labels
  require an explicitly promoted model AND a research gate declared by the approver at
  promotion (no default thresholds); fixture models do not meet the promotion criteria.
- Outcomes: `missing` means the endpoint bar is absent although later data exists; `expired`
  means no data arrived at or after the endpoint within the grace period. Neither is scored.
- Windows of evaluation are short on demo data; sparse segments are flagged SPARSE and must
  not be interpreted.
- Calendars: US holidays are tabulated 2024–2027; XETR/XTKS use weekday approximations and
  are marked unverified. Early closes are not modelled.
- The app is a native AppKit window around the loopback dashboard (WKWebView), not a
  SwiftUI rewrite. It was built and run on macOS 14 (Intel, in a VM), and the binary is
  universal (Apple silicon + Intel). It is signed ad hoc, so macOS may ask once before
  opening it.
- trade.xyz prices outside the underlying's hours come from the venue's internal oracle.
  Those days are excluded from bars and research.
- Launch-at-login and wake behaviour were verified by dry run and process checks, not by a
  full login/logout cycle on a reboot schedule. Notifications were verified to be accepted by
  `osascript`; actual banners depend on Notification Center settings.
- No profitability or predictive-performance claim is made or implied anywhere.

See `info/PROJECT_STATE.md` for the acceptance checklist and measured results, and `CLAUDE.md`
for the constraints the code must keep.
