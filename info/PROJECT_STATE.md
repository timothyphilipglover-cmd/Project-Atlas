# PROJECT_STATE — Market Intelligence

_Last updated: 2026-12-12 · Atlas directive (branch feature/atlas-directive) · see the last section_

## Requirements in scope (spec §02–§05, §21–§23)
- Research/paper only; no execution pathways of any kind.
- Combined watchlist of ≤ 50 stocks + crypto; explicit user approval for every addition;
  never auto-add; search/inspect/remove.
- Stable asset identifiers (class, venue, symbol, quote currency, provider mapping).
- Validated config, local data dir, logging with redaction, SQLite with migrations and
  uniqueness constraints, offline fixtures, secrets out of git.

## Environment (verified 2026-12-12)
| Item | Observed |
|---|---|
| Machine | MacBook Pro `Mac16,1`, **Apple M4** (4P + 6E cores) |
| Memory | 16 GB total; `memory_pressure` reported 70% free at setup |
| macOS | 27.2.1 (build 26B131), arm64 |
| Python | `.venv`: 3.12.16 + pytest 8.4.2; system `python3` is 3.9.6 (unsupported) |
| SQLite | 3.54.0 |

**Limitation:** the spec targets an **M4 Pro**; this machine is a base **M4** with the same
16 GB. Resource budgets (spec §18) must be measured on this machine, not assumed.

## Decisions
1. **Stack:** Python 3.12 stdlib-only runtime (`sqlite3`, `tomllib`, `argparse`, `logging`),
   pytest for dev. Reuses the prior session's scaffold. No Docker, no server yet. UI is a
   CLI for now; a lightweight macOS UI comes in a later milestone.
2. **Storage:** SQLite at `~/Library/Application Support/MarketIntelligence/market_intelligence.db`
   (override: `--data-dir` > `$MI_DATA_DIR` > `[data].dir`). WAL, foreign keys on, dir `0700`.
3. **Identifiers:** `asset_class:VENUE:SYMBOL:QUOTE`, upper-cased (`stock:XNAS:AAPL:USD`,
   `crypto:BINANCE:BTC:USDT`). Stocks: ISO-4217 quotes, symbols `^[A-Z0-9][A-Z0-9.\-]{0,9}$`.
   Crypto: quotes 3–5 chars (USDT/USDC), symbols `^[A-Z0-9]{2,12}$`. Venue/quote differences
   create distinct assets. Identifier columns are immutable (trigger).
4. **Provider mapping:** `asset_provider_symbols(asset_id, provider, provider_symbol)`,
   unique per provider. Populated for the `fixture` provider now.
5. **Cap:** configured `max_assets` (1–50) is checked in the repository inside
   `BEGIN IMMEDIATE`; SQL triggers enforce the hard 50 on insert and reactivation.
   Batch adds (`fixtures load`) are all-or-nothing.
6. **Approval:** the repository requires `approve is True`; CLI requires `--approve` for
   `asset add` and `fixtures load`, otherwise it previews and exits 3.
7. **Removal** is a soft delete; re-adding reactivates the same id. `asset_events` is an
   append-only audit log (triggers block UPDATE/DELETE).
8. **Migrations:** ordered `NNNN_name.sql` in the package, SHA-256 recorded; edited or
   unknown applied migrations are errors. Each runs in its own transaction.
9. **Config hard rules:** `research_only` must be true, `environment="research"`, unknown
   keys/sections rejected, secret-like keys rejected, only `fixture` provider accepted,
   `alerts.enabled=true` rejected until research gates are validated (spec §11).
10. **Run without install:** `bin/mi` sets `PYTHONPATH=src` and uses `.venv/bin/python`.

## Completed (Milestone 1)
- Package skeleton `src/market_intelligence/` with config, paths, logging (UTC, rotating,
  redacted, optional JSON), db (connection, migration runner, `0001_foundation`,
  `0002_asset_events`), registry (symbols, repository), fixtures (11 demo assets: 6 stocks
  across XNAS/XNYS/XETR/XTKS, 5 crypto across COINBASE/BINANCE/KRAKEN), CLI.
- CLI: `doctor`, `config validate`, `db migrate|status`, `asset list|show|add|remove`,
  `fixtures load`; `--json` output; distinct exit codes.
- README.md, CLAUDE.md, this file, `bin/mi` launcher. `pyproject.toml`: removed the
  `force-include` of migrations, since they sit inside the package directory. Not verified by a build; see Known issues.
- Data dir: created `0700`. Existing directories keep their permissions. Unwritable dir → exit 10.

## Tests
Command: `.venv/bin/python -m pytest`

Observed output (2026-12-12):
```
........................................................................ [ 75%]
........................                                                 [100%]
96 passed in 0.19s
```
Per file: `test_cli.py` 11 passed · `test_config.py` 24 passed · `test_logging.py` 6 passed ·
`test_migrations.py` 11 passed · `test_repository.py` 44 passed.
Focused subset `-k "persistence or migration or duplicate or invalid or limit or reactivat"`:
`53 passed, 43 deselected in 0.09s`.

Coverage of the required areas: persistence across reconnect; migrations (order,
idempotence, checksum tamper, rollback of a failed migration, unknown applied version,
status); duplicates (case-insensitive, same symbol different venue/quote is distinct,
provider-symbol clash); invalid symbols (15 cases incl. `AAPL;DROP`, blanks, bad quotes);
limits (50 ok / 51st fails, combined classes, removed rows don't count, reactivation
blocked at cap, configured lower cap, batch all-or-nothing, SQL trigger backstop).

Mutation check: disabling the approval guard failed 5 tests; bypassing the repository cap
count failed 8 tests. Both regressions are detected.

CLI smoke (`bin/mi --data-dir /tmp/mi-smoke …`): add without `--approve` → exit 3;
fixtures load → 11 added, repeated → 11 unchanged; duplicate → exit 6; `AAPL;DROP` →
exit 7; remove → soft-deleted and shown with `--all`; data dir mode `drwx------`.
`git add --dry-run .` lists no `.db`, `.venv`, cache or log files.

## Known issues / limitations
- No real data provider yet: fixture identifiers only, **no prices**. No search against a
  provider catalogue (only adding by explicit identifier) and no asset suggestions yet.
- Legend access, interfaces and terms are **unverified** (Prompt 02).
- Wheel/editable install (`uv pip install -e .`) has **not** been built or tested. It would
  download `hatchling`. Use `bin/mi`.
- Config secret-key filter matches substrings (`token`, `secret`, …), so a future key such as
  `max_tokens` (Claude cost cap, spec §17) would be rejected. Narrow the pattern when adding one.
- Venue codes are format-checked only, not checked against a MIC list.
- Resource use not yet measured (nothing long-running exists). Tests run in about 0.2 s.
- Nothing committed to git yet (repo has no commits).

## Unresolved dependencies
- Legend: identity, permitted API/export, coverage, freshness, rate limits, storage terms.
- Secondary free data provider (only if needed and permitted).
- Exchange calendars source; forecast endpoint conventions; minimum evaluation samples.
- OpenBB / GS Quant / TradingAgents evaluation (deferred, spec §17).
- Keychain integration (needed only once a credentialed provider exists).

## Next milestone
**Prompt 02 — Data providers and ingestion:** verify Legend access (or ship an inactive
adapter + manual import), interchangeable adapters (historical, latest, metadata),
deterministic fixture/replay adapter with synthetic OHLCV, UTC/observation/ingestion
timestamps, calendars, freshness states, validation, atomic persistence, and a data
inspection command.

---

## Milestone 2 — Data providers and ingestion (Prompt 02) ✅
- `providers/`: contract (`base.py`), deterministic **synthetic** fixture/replay adapter
  (seeded per asset, regime-switching random walk, ~0.4% planted gaps, optional fault
  injection), **inactive Legend adapter** (refuses all calls; status `unverified`),
  manual CSV import (requires `--permitted` + `--source`, provenance stored),
  rate limiter + bounded exponential-backoff retries (transient errors only).
- `calendars.py`: XNAS/XNYS with NYSE holiday table 2024–2027 (early closes not modelled);
  XETR/XTKS weekday approximation marked unverified; crypto 24/7 UTC days.
- `data/validation.py`: required fields, finite numbers, positive prices, volume ≥ 0,
  OHLC consistency, currency = asset quote, session must exist in calendar, no
  incomplete/future bars, batch duplicates collapse, conflicting duplicates rejected,
  outliers flagged (kept, never smoothed). `data/ingest.py`: incremental via checkpoints,
  one transaction per asset, rejections logged, stored observations immutable (conflicts
  rejected, original preserved), provider status/request counts. `data/store.py`:
  single-provider series, as-of guard (`observed_at <= t`), freshness
  `current|stale|incomplete|unavailable` kept separate from `data_status`
  `live|delayed|historical|synthetic`.
- Migration `0003_market_data`. CLI: `mi providers`, `mi data ingest|status|show|import-csv`,
  global `--as-of` replay clock.
- Tests: `.venv/bin/python -m pytest` → `140 passed in 0.42s`.
- Smoke (`--as-of 2025-06-30T23:00:00Z`): 11 fixture assets → 4986 rows inserted, 0 rejected;
  second run 0 received (incremental); status shows synthetic·current/incomplete with
  gaps; with the real clock (2026-12-12) every asset is correctly `stale`.
- Deferred: any real/secondary provider (pending verification, see docs/providers/).

---

## Milestone 3 — Local analytics and forecasts (Prompt 03) ✅
- `analysis/indicators.py`: SMA/EMA, Wilder RSI (matches the published Wilder reference
  sequence, 70.46), MACD, Bollinger, ATR/ADX (Wilder), rolling VWAP, ROC, realised vol,
  trailing z/min/max. Pure functions; values are causal (no future inputs).
- `analysis/features.py`: 16 features in 6 correlated **groups** with explicit minimum
  lookbacks; unmet lookbacks are `None` and listed in `missing`; 5 are "critical".
  `analysis/context.py`: overlapping regime descriptors (trend/volatility/liquidity with
  as-of percentiles), one evidence signal per group, evidence vs counter-evidence.
- `forecasts/conventions.py` (`conv-v1`): 1–5 completed sessions (stocks) / elapsed UTC
  days (crypto); reference = last completed bar observable at `as_of`; endpoint = n-th
  *calendar* session after reference (gaps can't shorten a horizon); direction vs a
  neutral band; missing endpoint ≠ neutral; grace period for missing outcomes.
- `forecasts/models.py`: persistence baseline + class-frequency baseline (abstains under
  60 labels). `forecasts/decision.py`: STRONG_BUY/STRONG_SELL only with a **validated
  gate**; otherwise NO_ACTION, or HOLD if a simulated position exists; incomplete,
  stale, contradictory or abstaining → NO_ACTION. No thresholds invented anywhere.
- `forecasts/engine.py`: as-of pipeline per asset × horizon, storing every state incl.
  abstentions; empirical expected range (10–90%) only with 60+ labels; invalidation
  conditions; bounded screening queue (`research_candidates`). Migration `0004`.
  CLI: `mi analyze`, `mi forecast list|show|revise`, `mi runs`.
- Tests: `.venv/bin/python -m pytest -q` → all pass (see run below).
- Smoke (`--as-of 2025-06-30T23:00:00Z`): 11 assets → 55 forecasts, all NO_ACTION
  (gate unvalidated), `probability_up` empty, ranges and evidence present, 6 screening
  candidates; revision created as a linked new record and the original unchanged.

---

## Milestone 4 — Backtesting and controlled learning (Prompt 04) ✅
- `evaluation/outcomes.py`: resolves forecasts at their recorded endpoint only (exact
  session, same provider); statuses `resolved|missing|invalidated|abstained`; grace period
  before "missing"; neutral predictions/outcomes scored separately; outcomes and
  invalidations immutable. `mi outcomes`.
- `evaluation/splits.py`: chronological purged split and expanding walk-forward folds;
  `assert_no_overlap` fails loudly if any label could reach a later segment.
- `evaluation/metrics.py`: accuracy + Wilson CI, precision/recall, confusion matrix,
  FP/FN, coverage, Brier, log loss, 10-bin reliability + calibration error; segments
  under 200 scored samples are flagged SPARSE.
- `evaluation/learned.py`: pure-Python L2 logistic regression (train-only standardisation,
  deterministic) + Platt calibrator fitted on validation only.
- `evaluation/harness.py`: per class × horizon: as-of samples → purged split → fit →
  calibrate → validation/test metrics for 2 baselines and raw/calibrated candidates,
  **matched-sample** comparison vs persistence, run manifest (code/data version, splits,
  seed), candidate registered, never promoted; `drift_report` (informational).
- `evaluation/registry.py`: predeclared `PROMOTION_CRITERIA` stored on every run before
  results; promotion needs an explicit human approver AND satisfied criteria; rollback
  re-activates a previous version and revokes the promotion. Engine resolver: active model
  (baseline until a promotion) + shadow candidates; models are scoped to their class and
  horizon and abstain outside it.
- CLI: `mi evaluate run|results`, `mi outcomes`, `mi models list|promote|rollback`,
  `mi accuracy`, `mi drift`. Migration `0005_evaluation`.
- Observed (fixture data, `--as-of 2025-06-30T23:00:00Z`): stock h1 → 1964 samples
  (train 1176 / val 391 / test 393), test accuracy 0.539 (CI 0.490–0.588), coverage 1.0,
  Brier 0.2495, calibration error 0.0028, vs persistence 0.4911 on 393 matched samples.
  Crypto h3 → 490 test samples, 0.504 vs 0.498. **These are synthetic-data results and
  are not evidence of predictive skill.** Tests prove later rows cannot change earlier
  features and that purged splits cannot leak overlapping labels.
  **Correction (audit 2026-12-12, A1):** the last claim was false. The purge counted rows,
  not time, so pooled multi-asset samples leaked labels across segments, and the guard
  checked the same row arithmetic. The numbers above were produced by that leaky split
  and by in-sample calibration error. Superseded by "Evaluation integrity" below.

---

## Milestone 5 — Optional intelligence integrations (Prompt 05) ✅
- Evaluation notes: `docs/integrations/oss-evaluation.md` (OpenBB, GS Quant, TradingAgents —
  all Apache-2.0, actively maintained, **all deferred**: each breaks the stdlib runtime or
  needs institutional/paid credentials) and `docs/providers/legend.md` (Legend = most probably
  legend.trade: trading API for your **own** account only, no market-data or other-trader
  endpoints, ToS forbids bots/scraping → inactive adapter + manual import).
- `research/base.py`: one `Evidence` schema for every module (module, as-of, horizon, status
  `ok|insufficient|unavailable|inactive`, direction, evidence, counter-evidence, uncertainty,
  provenance, `untrusted`); external text sanitised, capped, and flagged when it looks like an
  instruction — flagged text is stored inert, never followed. Strict `validate_ai_output`.
- `research/modules.py`: technical, quantitative, market_context, news_event (honestly
  `unavailable`: no verified permitted source), trader_pattern (`inactive` until validated).
  A failing module can't stop the others. Stored in `research_notes` (`mi research run|show`).
- `research/traders.py`: manual CSV import of user-selected traders (permission + provenance
  required), row validation, open/missing-price flags, duplicate detection, descriptive study
  only (explicitly *not* a ranking), derived features stay `inactive` until an explicit
  `mi traders validate --approve`. No copying, no auto-selection.
- `optional/ai.py`: Ollama adapter off by default; bounded queue, daily call budget, hard
  timeout, compact single-asset prompt only, schema-validated output stored as untrusted;
  graceful `disabled|unavailable|skipped|rejected` states. Claude gate disabled in this build
  (enabling it is a config error): requires explicit approval + positive task budget.
- Migration `0006_research`; CLI `mi research`, `mi traders`, `mi ai status|draft`.
- Tests cover: schema validation, injection flagging (inert), malformed/timeout/unreachable AI,
  queue and budget bounds, trader validation and selection-bias warnings, offline operation.
  Full suite: `..                                                                       [100%]`.

---

## Milestone 6 — Background service and alerts (Prompt 06) ✅
- `service/scheduler.py`: bounded per-job intervals, missed ticks collapse into one catch-up run,
  exponential backoff (capped 120 min) on failures, per-job checkpoints in `service_state`,
  transactional job writes, pause/resume/stop, first tick after wake resumes safely. Never
  claims to run while asleep/powered off. `service/health.py`: single-instance flock
  (`AlreadyRunning`), RSS/load/battery/memory-pressure probes, provider status, queue lengths,
  request counts, last-success timestamps, reduced workload on low battery/critical memory.
- `service/launchagent.py`: opt-in LaunchAgent (`--approve` required), plist written to
  `~/Library/LaunchAgents/com.marketintelligence.agent.plist`, `launchctl bootstrap/bootout`,
  clean uninstall. Actual launch-at-login behaviour **not executed in tests** (dry-run only) —
  recorded as unverified on this machine.
- `alerts/engine.py`: alerts only for validated STRONG states and invalidations; NO_ACTION
  never alerts; HOLD dashboard-only unless `notify_hold`; opt-in; stable event ids; state
  transitions + cooldown; quiet hours; permission failures recorded not fatal; every message
  labelled "Research / simulation only" and synthetic data flagged; test notification is
  visibly labelled TEST; original forecast untouched by invalidation alerts.
- Migration `0007_service`; CLI `mi service run|once|status|pause|resume|install|uninstall`,
  `mi alerts evaluate|test|list`.
- Tests: duplicate starts, crashed/interrupted tick recorded, backoff then recovery, missed
  intervals collapse, pause, bounded work, alert dedupe/cooldown/quiet hours/permission
  denial/NO_ACTION/HOLD, invalidation once, plist contents and opt-in, health snapshot.
  Full suite: see `pytest` output in Milestone 8.
- Deferred: Telegram (explicitly not implemented), real notification delivery test on the
  target Mac (requires a logged-in GUI session and user permission).

---

## Milestone 7 — Paper portfolio and UI (Prompt 07) ✅
- **UI decision:** this Python build has no `_tkinter`, and a native SwiftUI app would need
  Xcode and a second language. So the UI is a **loopback-only web dashboard built with stdlib
  `http.server`**, opened in the default browser. It binds to 127.0.0.1 only (config
  validation rejects other hosts). Every form carries a per-process action token; POSTs
  without it get 403. The dashboard never starts or stops the service process, so closing
  the browser doesn't stop monitoring.
- Screens: Overview (watchlist, freshness, synthetic badge, latest states, portfolio, alerts,
  service), Asset detail (metadata, provenance/calendar, price sparkline, 1–5 horizon
  forecasts with evidence/counter-evidence/invalidation, as-of indicators), Accuracy
  (resolved outcomes with CI/coverage/Brier/calibration error, SPARSE flags, walk-forward
  runs), Paper portfolio, Traders (research only, no ranking), Settings (validated config
  plus stored view filters), `/health` JSON. Empty and unavailable states are shown
  explicitly and never filled with placeholder numbers.
- `portfolio/ledger.py`: long-only, no leverage (≤ `max_position_pct` of equity), explicit
  approval for every open/close. Fills use the **first stored bar strictly after the
  decision time**; if there is none, it raises `FillUnavailable` rather than inventing a
  price. Each fill pays half the spread plus slippage, and fees in bps on notional, with
  each cost stored per trade. Marks use the latest real stored close and are labelled stale
  when more than `data.stale_after_periods` sessions behind. The summary covers equity,
  drawdown, exposure, realised/unrealised P&L and an optional buy-and-hold benchmark
  (shown as "unavailable" when not configured).
- Migration `0008_portfolio`; config `[sim]` and `[ui]`; CLI
  `mi sim init|open|close|mark|summary|history`, `mi ui serve [--open]|export --out DIR`.
- Launch: `bin/mi ui serve --open` → http://127.0.0.1:8765/ (Ctrl-C stops only the UI).
- Tests (`tests/test_portfolio_ui.py`, 15): fill arithmetic, costs, replay chronology
  (never fills on the decision bar), fill unavailable, realised P&L, approval/double-close,
  leverage cap, summary/benchmark, equity upsert, stale vs fresh marks, empty-state
  rendering, all screens over HTTP, settings persistence, bad token 403, pause/resume via
  the UI only writes service state, static export.
- Manual smoke test (fresh data dir, 11 fixture assets ingested, 9834 rows): `/`, `/asset`,
  `/accuracy`, `/portfolio`, `/traders`, `/settings`, `/health` → 200; unknown → 404; bad
  token → 403; `lsof` shows LISTEN on 127.0.0.1:8765 only.
- Full suite: `254 passed in 5.80s` (`pytest -o addopts="" -q`).

---

## Milestone 8 — Final verification and release (Prompt 08)

### Defects found and fixed in this pass
1. **Real notifications never displayed.** The alert text was embedded as JSON string
   literals in AppleScript source. `json.dumps` escapes non-ASCII as `\uXXXX`, which
   AppleScript can't parse, and every title contains "—", so `osascript` failed with exit 1
   and the failure was misreported as "notifications may be denied". The text is now passed
   as argv to a fixed script. This also means untrusted text can never become AppleScript.
   Reproduced on this Mac before the fix (`syntax error -2741`); delivery is accepted after it.
2. **A validated STRONG state could be hidden.** Every active model ran for every asset
   class and horizon. Out-of-scope models wrote abstaining NO_ACTION records with the same
   as-of, and `latest_forecasts` kept one of them arbitrarily. Now `models_for()` writes
   exactly one active record per (asset, horizon, as-of), and the baseline covers horizons
   with no in-scope learned model. Regression test added; one old test that asserted the
   faulty behaviour was corrected.
3. **The service only ever refreshed the first 10 assets.** `_watchlist()` always took the
   first `assets_per_tick` ids, so with 50 assets the other 40 were never ingested or
   analysed. It now uses a persisted round-robin cursor per job (bounded work per tick,
   full coverage in ⌈50/10⌉ = 5 ticks, survives restarts). Regression test added.
4. **Backup/restore was missing.** Added `mi db backup|verify|restore` (see below).

### Acceptance checklist (spec §23 + Prompt 08)
Legend: PASS = verified by observed test or command output · PARTIAL · NOT TESTED · N/A

| Area | Criterion | Result | Evidence |
|---|---|---|---|
| Data | ≤ 50 combined assets, enforced twice | PASS | repository + trigger tests; bench registers exactly 50 |
| Data | Explicit approval for additions | PASS | `approve is True` tests; CLI exit 3 |
| Data | Verified provider access | PARTIAL | fixture verified; Legend inactive (no permitted data API); no real provider enabled |
| Data | Freshness / missing-data status visible | PASS | freshness tests; dashboard columns; stale marks in ledger |
| Data | No duplicate records | PASS | unique constraints, conflict detection, alert dedupe tests |
| Data | Offline fixtures | PASS | whole suite + demo run offline |
| Forecasts | Separate 1–5 day records | PASS | e2e: 15 records = 3 assets × 5 horizons |
| Forecasts | Reproducible as-of inputs, no leakage | PASS (after audit fixes) | `test_no_lookahead_features_identical_with_future_data`; time-purged splits (A1); `test_historical_research_ignores_everything_recorded_after_as_of` (A5) |
| Forecasts | No fabricated confidence; explicit abstentions | PASS | e2e asserts `probability_up` is NULL unless calibrated; no STRONG without a gate |
| Forecasts | Immutable forecasts and outcomes | PASS | trigger tests (UPDATE/DELETE abort) in e2e |
| Learning | Chronological evaluation, leakage tests | PASS (after audit fix) | `test_harness_folds_never_leak_labels_across_pooled_mixed_venue_assets` (was FAIL: row-based purge, A1) |
| Learning | Baseline comparison, calibration, sample counts | PASS | matched-sample comparisons; SPARSE flag shown on dashboard (e2e) |
| Learning | Shadow / rollback | PASS | promotion/rollback tests; candidates never auto-promote |
| Integrations | OpenBB, GS Quant, TradingAgents reviewed | PASS (deferred) | `docs/integrations/oss-evaluation.md` |
| Integrations | Optional Ollama/Claude, no dependency on either | PASS | both off; full suite and benchmark run without them |
| Traders | Manual selection, permitted data, independent validation | PASS | trader import tests; features inactive until validated |
| Ops | Service survives UI closure | PASS | real processes: UI killed, service PID alive, ticks recorded |
| Ops | Survives temporary failures | PASS | backoff/recovery and fault-injection tests |
| Ops | No promise of sleep/offline operation | PASS | catch-up tick only; README wording |
| Ops | Wake recovery on real hardware | NOT TESTED | simulated (missed ticks collapse); Mac was not put to sleep |
| Ops | Launch-at-login on real hardware | NOT TESTED | plist dry run verified (RunAtLoad, KeepAlive on failure, argv); not installed, to avoid changing login items without your approval |
| Ops | Notifications respect permissions + dedupe | PASS / PARTIAL | dedupe/cooldown/quiet-hours/denial tests; `mi alerts test` accepted by osascript (exit 0); whether the banner appeared depends on Notification Center settings and was not visually confirmed |
| Ops | Backup / restore | PASS | tests (round trip, tamper, junk, newer schema, lock); real CLI round trip |
| Ops | Measured Mac resource use | PASS (this machine) | below; M4 Pro target not measured |
| UI | States, reasoning, history, health, paper positions | PASS | screen tests + HTTP smoke test |
| Safety | No real-money execution, credential requests or copy-trading | PASS | `test_security.py` source scan, route/CLI allow-lists |
| Safety | Untrusted content cannot issue commands | PASS | injection flagging; argv-only notifications; no eval/exec/shell |
| Safety | Secrets/config/log redaction | PASS | config rejects credential keys; redaction test; git scan |
| Deps | Licences / pins | PASS | runtime stdlib only (`dependencies = []`); pytest is dev only |

### Measured results (`scripts/bench.py`, `docs/benchmarks/2026-12-12-m4-16gb.json`)
Machine: MacBook Pro Mac16,1, **Apple M4 (not M4 Pro)**, 16 GB, macOS 27.2.1, Python 3.12.16.
50 synthetic fixture assets (25 stocks, 25 crypto), no network, AI disabled.

| Measure | Result |
|---|---|
| RSS after imports | 28.8 MB |
| Idle tick (nothing due), median of 20 | 0.08 ms |
| First tick, default batch of 10 assets (cold ingest + analysis) | 0.23 s wall / 0.23 s CPU |
| Full tick, all 50 assets (incremental ingest + 250 forecasts) | 0.52 s wall / 0.52 s CPU |
| Analysis only, 50 assets × 5 horizons | 0.45 s |
| Dashboard render: overview / asset / accuracy | 94 ms / 6 ms / 1 ms |
| Peak RSS (whole run) | 70.1 MB |
| Database size (22.9k observations, 600 forecasts) | 15.6 MB |
| Ticks to cover all 50 assets at default batch size | 5 |
| Provider requests (fixture, whole run) | 100 |
| Queues at end | ai_jobs 0, research_candidates 21 |
| Optional inference | not measured (disabled, not installed) |

The 16 GB budget is comfortably met **on this M4 machine**. That is not a measurement on the
M4 Pro target, and fixture data is far smaller per request than a real provider.

### Tests
Full suite: `273 passed in 6.49s` (`.venv/bin/python -m pytest -o addopts="" -q`).
New in this milestone: `tests/test_e2e.py` (fixture → screening → forecast → persistence →
simulated alert → outcomes → evaluation → dashboard; leakage; backup/restore),
`tests/test_security.py`, and regressions for fixes 2 and 3.

### Release readiness
**Ready as a local research/demo build on fixture data.** Not ready for real-market research
until these blockers are resolved:
1. No permitted live market-data provider is enabled (Legend has no data API; choose and
   verify a provider and its terms).
2. No model has passed promotion on real data, so STRONG states never appear in normal use
   (by design).
3. Launch-at-login and wake recovery have not been exercised on real hardware; run
   `bin/mi service install --approve`, log out and in, then check `bin/mi service status`.
4. Non-US calendars are approximations.
Unsupported features stay disabled: alerts (opt-in), LaunchAgent (opt-in), Ollama (off),
Claude (hard-disabled), Legend (inactive), trader-derived features (inactive).

---

## Evaluation integrity — audit roadmap item 1 (2026-12-12) ✅
Audit report: `docs/audit/Market_Intelligence_Implementation_Audit_2026-12-12.docx` (untracked).
Fixed defects A1, A3 (scope below) and A4. Crypto h3 also checked: 3 folds, gap 1 day.
- **Splits purge by time, not rows** (`evaluation/splits.py`). Each sample carries `as_of`
  (reference session close, UTC) and `label_at` (endpoint session close, UTC). Segments
  are cut on distinct `as_of` instants, so a timestamp is never split across segments.
  An earlier-segment sample is kept only if its label is known strictly before the next
  segment's first forecast time; `embargo` (default 0) widens that by N distinct instants.
  The guard raises `LeakageError` and runs on every fold. Note that with mixed venues an
  "instant" is one venue's close, so `--embargo 1` is a fraction of a trading day.
- **Real expanding walk-forward**: default 3 folds (`mi evaluate run --folds N --embargo N`).
  The last 30% of instants is split into test blocks, validation is the 25% of instants
  before each block, and training is everything earlier. Results are stored per fold
  (`f1:train` … `f3:test`) plus pooled out-of-sample `oos:test`. The manifest records
  `fold_windows` (from/to/samples/purged), `purge` rule and `embargo`.
- **Criteria judge the registered model**: the last fold's model, on its own held-out
  test block. Calibration error is now measured on that test block (it was measured on
  the validation set the calibrator was fitted to). Improvement is measured against the
  **best** baseline (persistence or class frequency) on samples all models scored.
- **Every declared criterion is enforced**: `min_train_samples` and
  `require_calibrated_probabilities` were declared but unchecked. `promote()` rejects an
  unknown evaluation run. The CLI records the true run id from the model spec (it recorded
  `"?"`), and the CLI dry run reuses the registry's criteria check.
- Observed after the fix (fixture data, 6 stocks on XNAS/XNYS/XETR/XTKS, clock 2026-12-12):
  h1: 4164 samples, last-fold test accuracy 0.5164 on 426 (CI 0.469–0.5635), calibration
  error 0.03819, +0.0164 vs best baseline (class frequency 0.5). Pooled over all three test
  blocks: 0.512 on 1254.
  h5: 0.4917 on 421, +0.0048, and promotion is blocked ("improvement below declared
  minimum"). Every label-to-next-segment gap is positive (4.5 h to 14 h). **Synthetic
  data; not evidence of skill.**
- Tests: `283 passed in 12.37s` (was 273). New regressions cover time purging on pooled
  mixed-venue assets (independent recomputation from exchange calendars), embargo,
  timestamp integrity, the leaky-fold guard, test-segment calibration, the best-baseline
  comparison, criterion enforcement, the unknown-run check, the true run id via the CLI,
  and distinct run ids when folds, embargo or band change (they collided before).

### Still open from the audit at that point (resolved in the next section)
- A2: the gate is hardcoded (0.55 / 2) in `registry.promote` and `active_models`, and
  `gate_json` is ignored.
- A3 (rest): `promote()` retires active models of every class, and it still trusts
  caller-supplied metrics instead of reloading them from the stored run (roadmap item 3).
- A5: research modules (`_series`, `market_context`) ignore `as_of`, which is look-ahead.
- A6: `research_candidates` is write-only and unbounded. A7: `provider.latest()` is unused.
  A8: no `expired` forecast status. A9: no Host/Origin check in `ui/server.py`.
- Debt: the UI issues SQL directly, contrary to the module boundary in CLAUDE.md.


---

## Audit remediation — A2, A3, A5–A9 and UI SQL (2026-12-12, commit 38e371a)
Every item was written test-first; each new test was observed failing for the intended
reason before the fix (exception: the A7 contract test, which pins existing behaviour).

**A2 — gate thresholds.** The hardcoded `Gate(True, 0.55, 2)` in `active_models` and the
default `gate_json` in `promote` are gone. The gate comes only from `gate_json`, which the
approver declares at promotion (`--gate-min-probability P --gate-min-groups N`, validated:
0.5 < P < 1, 1 ≤ N ≤ 10, exactly those two keys). There is no default number: without a
declared gate, or with a malformed or unknown-key gate, the model is active and the gate is
closed, so no STRONG states. `decide()` enforces both thresholds (checked). The gate is
also recorded in the promotion's `criteria_json`. Every declared promotion criterion is
enforced; a criterion this code does not know, or a missing one, blocks promotion.

**A3 — promotion and rollback.**
- `promote(conn, model_id, version, approved_by, gate=None)` no longer accepts metrics.
  `promotion_review()` reloads everything from the database: the run named in the model
  spec, its predeclared `criteria_json` and its stored `metrics_json`. The run must have
  status `ok`, must have evaluated exactly this `model_id@version`, and must match the
  model's class and horizon. The CLI dry run shows the same review.
- Migration `0009_promotion_integrity`: `evaluation_runs.metrics_json`/`comparisons_json`
  (written once by the harness), a write-once trigger (a finished run, its criteria and its
  manifest cannot change), and `one_active_per_scope` (unique per spec asset class and
  horizon) replacing `one_active_per_model`. That old index allowed only one active
  `logistic_stock` model across all horizons.
- Promotion and rollback retire only models in the same (class, horizon) scope. Rollback
  revokes only the displaced model's open promotion, restores the target's recorded gate,
  and refuses a version that was never promoted (it would have bypassed review).
- Behaviour change: runs created before 0009 have no stored metrics, so their candidates
  cannot be promoted; re-run the evaluation.

**A5 — research look-ahead.** `technical`, `quantitative` and `market_context` read bars via
`load_series(..., available_at=as_of)` from one provider per asset. `market_context` used
raw SQL with no as-of or provider filter, so it also stitched providers. `trader_pattern`
uses only studies with `created_at <= as_of`. Regression: research at 2025-03-31 is
identical before and after three more months of own and peer bars plus a later trader
study, and the later data does change research at the later time.

**A6 — research candidates.** `forecasts/candidates.py`: live queue ≤ `candidate_queue_max`
across runs (a newer screening of an asset marks its older queued row `skipped`; overflow
becomes `dropped`); history ≤ new `analysis.candidate_history_max` (default 500, 50–100000,
≥ queue max; in the dataclass and `config.example.toml`). Pruning deletes `dropped`, then
`skipped`, then `done`, oldest first, and never the live queue or an asset's newest row.

**A7 — `provider.latest()`.** Kept intentionally unused, documented on the contract
(`providers/base.py`) and at the ingest call. Every adapter implements it as `history()[-1]`
at the same request cost, so calling it would add requests without information. A contract
test pins its behaviour for fixture, manual CSV and Legend (unavailable). No provider added.

**A8 — expired outcomes.** Migration `0010_outcome_expired` rebuilds `forecast_outcomes`
(rows copied, immutability triggers recreated, plus a CHECK that only `resolved` may carry
`is_correct`/`realized_direction`). Rules, which never overlap: after the grace period of
`MISSING_GRACE_SESSIONS` sessions, an absent endpoint bar is `missing` if the source has
later bars (a gap), and `expired` if it has none at or after the endpoint (the data
stopped). Neither is scored, and neither reopens. Reported separately in `OutcomeReport`,
`summarise`, `mi outcomes`, `mi accuracy` and the dashboard accuracy page.

**A9 — dashboard Host/Origin.** Every request needs `Host` = 127.0.0.1, localhost or [::1]
on the server's own port (no Host → 403), which defeats DNS rebinding before the page and
its action token are served. Any request carrying `Origin` must come from those origins.
Live check on a temp data dir: loopback GET 200; `Host: evil.example:8765` 403;
cross-origin POST 403.

**Architecture — no SQL in `ui/`.** Pages now call owner-module functions:
`AssetRepository.list/get`, `data.store.latest_bar` (one provider, as-of; the overview
previously took the newest row across providers), `alerts.engine.alert_counts`,
`evaluation.outcomes.accuracy_by_segment` (also used by `mi accuracy`) and `summarise`,
`evaluation.harness.recent_runs`, `ledger.equity_curve/closed_positions`,
`traders.recent_imports/recent_studies`, and the new `service/preferences.py`
(`app_settings`, values validated against fixed choices). Enforced by a source-scan test.

**Migration rehearsal.** 0009 and 0010 were applied to a copy of the real DB (made with
`VACUUM INTO` over a read-only connection): `applied: 0009, 0010`, `integrity_check` ok, and
the real file's hash was unchanged. That DB holds no outcomes, runs or models yet, so the
row-copy path is proven by `test_expired_outcome_migration_keeps_rows_and_immutability`.

**Process note.** I stopped my own earlier dashboard process (`bin/mi ui serve`, started in
this session against the real data dir) before adding migrations, because the dashboard
migrates on every request. The real DB was confirmed still at 0008. It will move to 0010
the next time `bin/mi` runs against it.

### Tests
Full suite: `299 passed in 17.35s` (`.venv/bin/python -m pytest -o addopts="" -q`), was 283.
Per file: analytics 14 · calendars 6 · cli 11 · config 31 · data 33 · e2e 5 · evaluation 42
· forecast_engine 13 · logging 6 · migrations 12 · portfolio_ui 17 · repository 44 ·
research 30 · security 13 · service 22.
New tests:
- evaluation: stored metrics reloaded and caller metrics rejected; write-once runs; a run
  vouches only for its own model; every declared criterion enforced, including unknown
  criteria; CLI refuses fabricated notes; same-scope retirement; gate from `gate_json`,
  failing closed; scoped rollback; missing vs expired; expiry waits for grace; the CLI
  preview validates the declared gate (checked by mutation: fails without the fix).
- migrations: 0010 keeps rows and immutability.
- research: no look-ahead. config: history capacity. engine: bounded queue and history.
- data: `latest()` contract. UI: foreign Host and cross-origin POST. security: no SQL in `ui/`.

Changed expectations (by design):
- `test_abstained_missing_and_invalidated` is now `..._expired_...`: a far-future
  endpoint with no later data is `expired`, not `missing`.
- The CLI promotion test is inverted: fabricated notes must be refused.
- Promotion mechanics tests use a labelled TEST FIXTURE run with fabricated stored
  metrics, because fixture data never passes the criteria.

### Remaining limitations
- `market_context` peers are the current active watchlist, not historical membership.
- The recorded `data_stale` invalidation condition is still not evaluated by the resolver
  (pre-existing, found while doing A8).
- No procedure derives or validates gate thresholds from evaluation data. Strong states
  need an approver-declared gate.
- Promotion trusts the local database: anyone who can write to the SQLite file can
  fabricate a run, as the test fixture does. This is the local single-user threat model.
- Nothing consumes the research-candidate queue (nothing marks `done`). It is now bounded.
- Requests without `Origin` (non-browser clients) are allowed; the action token is still
  required for POST. HTTP/1.0 clients that omit `Host` are refused.
- `scripts/bench.py` was not re-run. Its `research_candidates` 21 predates the bound.
- `PROJECT_STATE.md` and both `.docx` files now live in `info/`; CLAUDE.md and README.md
  point there.

## Provider milestone — lawful historical data (2026-12-12, commit 2005540)
Decision record: `docs/providers/decision-record-2026-12-12.md`. Legend recheck appended to
`docs/providers/legend.md` §7.

**Decision.** No network adapter was added. Legend stays inactive and the fixture stays
the offline default. The precise blocker: no candidate's storage and use terms could be
verified from official pages.
- Coinbase: the Exchange docs say API use binds the user to the Market Data Terms, but
  `coinbase.com/legal/market_data` returned HTTP 403 (twice). Reported excerpts restrict
  use to personal or research purposes, ban redistribution, and bar using the data to
  benchmark or improve ML models without written consent. That conflicts with this app's
  evaluation and learning pipeline.
- Kraken: the endpoint and limits are verified, but the current docs carry no data-use
  notice. It returns only the 720 most recent daily bars ("older data cannot be retrieved").
- Stooq: since 2026 it reportedly needs a CAPTCHA-issued key and a browser check. The
  terms page rendered empty. It is usable only as a manual browser download.

No request was sent to any data endpoint. No accounts, keys or paid access were created.

**Implemented instead (test-first): strengthened manual historical import.**
- New `data/manual_import.py`: `import_csv`, `inspect_csv`, `ImportRefused` (carries the
  exit code), `RESTRICTED_SOURCES`.
- It fixes a real defect: two `--source` labels for one asset used to mix silently into
  the single `manual` series. A second source is now refused, and observations remain
  append-only.
- Provenance per run: sha256, bytes, rows, first and last date, source, `exported_on`,
  and the permission confirmation, hashed from the same bytes that were parsed.
- `ManualCsvProvider` accepts pre-read content and a spreadsheet UTF-8 BOM.
- CLI changes:
  - `data import-csv` gains `--exported-on`. Exit codes: 3 without `--permitted`;
    7 for a restricted source, mixing or an oversized file; 9 for a missing file.
  - New `data inspect-csv` dry run. It never writes, and never adds assets.
- README: corrected the non-existent `data freshness` command to `data status`, and
  documented inspect and import.

**Tests.** Full suite: `311 passed in 17.59s` (`.venv/bin/python -m pytest -o addopts="" -q`),
up from 299. `tests/test_manual_import.py` has 12 tests:
- second-source refusal plus same-source idempotency
- provenance fields
- refusals: no permission, Legend, Coinbase
- Coinbase, Kraken or Stooq in `providers.enabled` is a config error
- inspect is read-only (`total_changes` unchanged) and reports rejects, gaps, ranking and
  watchlist status
- the crypto date convention
- malformed files: missing column, a non-numeric row among good rows, the row cap
- a spreadsheet byte-order mark is accepted
- a partial multi-asset batch keeps checkpoints only for the assets that succeeded
- CLI end-to-end

The first run failed at import (module missing). A mutation check then showed the mixing
and restricted-source tests fail (`DID NOT RAISE`) when those guards are disabled.
The config, partial-batch and crypto-date tests characterise behaviour that already existed.
How the task's required tests are covered:
- mapping collisions: `test_provider_symbol_cannot_map_two_assets`
  (`test_repository.py`), `test_conflict_with_stored_observation_preserves_original`
  (`test_data.py`), and the new second-source refusal
- rate limiting: not applicable to local files; covered by the existing `RateLimiter` and
  bounded-retry tests in `test_data.py`
- offline fallback: `test_inactive_legend_does_not_block_others` (`test_data.py`) and the
  new `test_cli_inspect_then_import_then_analyse_offline`
- unauthorized sources: refusals, plus the config rejecting unknown providers
`test_network_access_is_loopback_only` is unchanged and passes.

**Smoke test (isolated).** Run through `bin/mi` with a temporary `--data-dir`, deleted
afterwards; the real data dir was not used. The input was a **synthetic** 374-row CSV from
the fixture generator (AAPL, 2024-01-02 to 2025-06-30).
- `inspect-csv`: 374 valid, 0 rejected, 0 gaps.
- Import without permission: exit 3. Legend source: exit 7.
- Import: 374 inserted. Second source: exit 7. Same-source re-import: 374 duplicate.
- `data show`: via `manual`, `historical`.
- `analyze`: 5 forecasts stored.

### Remaining limitations
- No verified network source of real history. Real data needs a user-downloaded file.
- Manual imports are stored with `is_synthetic=0`. The app cannot verify the user's
  `--permitted` claim or the label; both are recorded as provenance.
- A manual series cannot be replaced by another source, because observations are
  append-only by design.
- Restricted-source matching is by label word, so a mislabelled file is not detected.
- Venue integrity is not enforced. A file must hold prices from the asset's own venue and
  quote currency, and the importer cannot check this. A `COINBASE`-venue crypto asset has
  no permitted real-data route: Coinbase is a refused source, and other exchanges' files
  would mix venues.
- `inspect-csv` does not compare against stored rows. Provenance `first`/`last` describe
  the file, not the stored range: rows after the last completed session are skipped on
  import.
- Adjustment (splits and dividends) is whatever the file says, via the optional
  `adjustment` column (default `none`). Stooq data is reportedly unadjusted.

## Versioned calendars (2026-12-12, commit 2005540)
Docs: `docs/calendars.md` (sources, retrieval dates, coverage, unsupported list). Version
`cal-2026.12.12+tz2026f`: the calendar tables plus the system IANA tz database read by
`zoneinfo`.

**Audit result.** The cal-v1 NYSE table (2024–2027) matched the official NYSE Group
releases date for date, including the 2025-01-09 closure, but it had no early closes and
used a 09:00 open. Other venues were weekday approximations that counted as sessions.

**Built (test-first).**
- `Calendar.state(d)` returns open, early_close, special, closed or unknown.
- Verified ranges:
  - XNYS 2024–2028, with 11 early closes at 13:00 ET.
  - XNAS: the same table, from the NYSE Group schedule. This is a judgment call, because
    Nasdaq's own calendar was not retrievable; its alert ETA2026-69 confirms Thanksgiving
    2026.
  - XETR 2026–2028, from the Deutsche Börse PDF and calendar page, with 2026-12-30 and
    2027-12-30 marked special.
- Opens: 09:30 ET for XNYS/XNAS, 09:00 CET for XETR.
- Unknown dates are never confirmed sessions:
  - `add_sessions` raises `CalendarUnknown`, and the forecast abstains with no endpoint.
  - Data acceptance stays permissive, with a `calendar_unverified` flag.
  - Gaps are assessed only on confirmed sessions.
- Convention `conv-v2`:
  - The endpoint is counted from the calendar's latest completed session at the forecast
    time.
  - If the reference bar is not that session (missing or late data), the forecast
    abstains instead of shortening the horizon.
  - Early closes set `observed_at` and the evaluation deadline.
- Migration `0011_calendar_version.sql`: `forecasts.calendar_version`, NULL on old rows.
  Old rows resolve with the frozen `cal-v1` calendars, so their grace windows are
  unchanged.
- Ingest provenance and evaluation run ids include the calendar version.
- `mi calendars` lists coverage. `data status` and `inspect-csv` show unverified-day
  counts and calendar status. Dashboard Settings → "Trading calendars" shows the same.

**Migration rehearsal.** Run on a read-only `.backup` copy of the real DB, since deleted.
- Migrations 0009, 0010 and 0011 applied (`max(version)` 0008 → 0011).
- The 55 forecasts kept `calendar_version` NULL and stayed `conv-v1`; observations stayed
  at 9,834.
- `outcomes` ran clean with nothing due: those forecasts were created 2026-12-12, with
  deadlines 2026-12-13 to 2026-12-18.
- The real DB is still at 0008 and moves to 0011 on the next `bin/mi` run.

**Tests.** Full suite: 339 passed (was 311). `tests/test_calendar_coverage.py` has 28
tests:
- weekends, holidays and early closes
- DST, for the US, Europe and the mismatch weeks
- Xetra coverage
- unverified exchanges and out-of-range dates
- crypto UTC days
- version and coverage
- flagged unverified bars; partial early-close bars rejected before 13:00 and accepted
  after
- conv-v2 and calendar version recorded
- endpoint across Thanksgiving, with an early-close deadline
- a missing latest bar abstains with a calendar-anchored endpoint
- XTKS abstains with no endpoint
- frozen cal-v1, and a legacy record resolving with the v1 grace window
- CLI and dashboard coverage display

With the previous `engine.py` restored, 3 of the 4 engine tests failed: the version
record, the missing-latest-bar abstention and the XTKS abstention. The fourth passed,
because the calendar alone drives it.

Deliberately changed expectations:
- `test_fixture_ingest_to_stored_forecasts` now expects `conv-v2`.
- `test_unverified_venues_are_marked`: XETR is now verified for 2026–2028.
- `test_strong_states_require_validated_gate` and
  `test_engine_uses_promoted_model_with_calibrated_probabilities` now ingest the
  2025-07-01 session before analysing at 2025-07-01. They previously forecast from the
  2025-06-30 bar, a 1-session-shortened horizon, which conv-v2 refuses.
- The stdlib-only test caught a `tzdata` import fallback, which was removed.

**Unsupported exchanges and ranges:**
- XTKS: JPX returned HTTP 403.
- XETR before 2026.
- XNYS/XNAS outside 2024–2028.
- Every other venue code.

In the fixture demo, XETR and XTKS forecasts dated in 2024–2025 now abstain, by design.

## Dashboard pass (2026-12-12, commit 2005540)
The request was "improve the dashboard". Changes in `ui/render.py` and `ui/server.py`
were written test-first, in `tests/test_dashboard_design.py` (8 tests).

**Defects found and fixed:**
- The Overview "Paper portfolio" card showed escaped markup
  (`<span class="muted">no paper account…`).
- XTKS and XETR rows said "abstain / not_supported" with no reason.
- Freshness read "current" on calendars where gaps are never checked; those rows now say
  "gaps not checked (calendar unverified)".
- Raw JSON was rendered in the Invalidation column, cut mid-word.
- Unformatted prices appeared (e.g. 180.77406).
- With one equity mark, the portfolio said "No equity history yet".
- An empty position note rendered as "unavailable".

**Per page:**
- **Overview** is now a "research board":
  - a one-sentence summary: places used of the cap of 50, synthetic or historical counts,
    assets abstaining on every horizon, strong-label count
  - per asset: symbol with class, venue and quote; a data badge and freshness; the last
    close and its date
  - a five-cell horizon strip (▲ up, ▼ down, ◆ neutral, hatched ○ abstain, · not
    analysed). Each cell has an `aria-label` and title giving direction, probability
    status, research state and the abstention reason.
  - the h1 state, muted when it is NO_ACTION
  - a legend
- **Asset page:**
  - a facts list: asset, data, calendar note and unverified-day count, calendar version
  - a dated close chart with a price axis, first and last dates, the last-close dot, and
    missing confirmed sessions marked on the baseline
  - per-horizon blocks: endpoint and deadline, reason, invalidation in words (only for
    directional calls), and evidence or counter-evidence in a disclosure
  - a shared abstention reason stated once
  - regime shown as text
- **All pages:**
  - the nav marks the current page (`aria-current`), and the header shows the replay
    clock ("as of … UTC")
  - tables scroll inside a wrapper
  - visible keyboard focus
- **Settings:** a calendar-coverage table.

**Visual system.** Cool paper and ink, with blue and orange for up and down (colour-blind
safe, always paired with a glyph) and ochre for caution. Iowan Old Style for headings,
Avenir Next with tabular figures for data. These are system fonts, so nothing is fetched,
in keeping with the loopback-only rule. The card grid and all-caps section labels were
removed.

**Verification.**
- Full suite: 347 passed (339 before).
- Pages were rendered from synthetic fixture data in a temporary data dir, captured as
  Quick Look thumbnails (light mode, desktop width) and reviewed. The dir was deleted.
- Pages viewed: Overview, AAPL, 7203 (XTKS), Paper portfolio (one position), Accuracy,
  Settings, Traders.
- Dark mode and the ≤640px layout are styled but were **not** viewed.


## Repository clean-up and stability pass (2026-12-12)

Scope: health, market-data verification, test/build checks, security review. No features,
no schema changes, no data-directory checks against the real store.

**Fixed.**
- 19 unused imports removed across 11 modules and tests (AST scan; `from __future__ import
  annotations` excluded as a false positive).
- `cli_ui.py` no longer uses `__import__` to reach the dashboard class; it imports it plainly.
- `cli_service.py` now imports `AlreadyRunning`/`ServiceLock` from `service.health`, their
  defining module, instead of relying on a re-export from `service.scheduler`; the unused
  re-export is gone.

**Verified.**
- Full suite after the edits: 347 passed in 18.78s. `compileall` clean over `src`, `tests`,
  `scripts`. No linters, type checkers or build backends are installed in `.venv`
  (stdlib-only runtime), so none were run; `pyproject.toml` declares hatchling only.
- End-to-end market data in a temporary `--data-dir`: migrations 0001–0011 applied;
  fixtures loaded 11 assets; ingest stored 9,830 rows with 0 rejected; `data status` shows
  all series current, with XTKS flagged `calendar-unverified` rather than assumed open.
- Manual-import guards: no `--permitted` → exit 3; restricted source label ("Legend
  export") → exit 7 with the reason; a second source for a one-source series → exit 7;
  inconsistent OHLC and duplicate dates recorded as rejections and kept out of bars; a
  clean CSV imported three sessions, visible via `data show`.
- Security: no secret-looking strings or credential files in tracked files; dashboard binds
  loopback hosts with Host-header validation; no order/brokerage/execution surface exists
  (only the documenting docstring and the config key denylist); `sim open` still requires
  `--approve`. Redaction, loopback and secret-key tests pass with the suite.
- The real data directory was not touched; migrations 0009–0011 apply on the next `bin/mi`
  run (rehearsal on a copy passed in the calendar milestone).

**Known limits.** No network provider is enabled, so external-failure behaviour is exercised
only through fixtures and unit tests. `db verify` was not run (it expects a file argument;
covered by tests). Nothing was pushed; no remote is configured.

## Dataset manifest, corporate actions and data quality (2026-12-12, uncommitted)

Built test-first. The lead wrote the tests, migration 0012, the ingest changes and
`data/corporate_actions.py`. Three parallel subagents (Sonnet) built the manifest, quality
report and harness gate; outcome scoring and the forecast engine; and the CLI, docs and
README. The lead reviewed and integrated their work.

**Behaviour changes.**
- `data import-csv` needs `--adjustment none|split|split_dividend` unless the file has an
  `adjustment` column. Before, unlabelled files were silently treated as unadjusted.
- Each series has one adjustment basis. Rows on a different basis are rejected on every
  ingest path, and a CSV import declaring a different basis is refused.
- A re-delivery that disagrees with a stored bar is now an explicit row in
  `observation_corrections` (counted as `corrected`, not `rejected`). The stored original
  still wins and is never overwritten.
- An interrupted ingest leaves no partial batch, marks its run `failed`, and counts only
  batches that committed.
- New outcome status `void`: a corporate action with no known price factor inside the
  forecast window. It is reported separately and never scored.

**Migration 0012** (`0012_dataset_integrity.sql`):
- adds `ingest_runs.rows_corrected`;
- adds `observation_corrections`, `action_imports` and `corporate_actions`, all append-only;
- rebuilds `forecast_outcomes` to allow `void` (same pattern as 0010).

Rehearsal on a `.backup` copy of the real DB:
- 0009–0012 applied; observations 9,834, forecasts 55 and active assets 11 were unchanged;
- both outcome triggers were recreated; `integrity_check` ok; `foreign_key_check` empty.
- The real DB has 0 outcomes, so copying existing outcome rows was not exercised on real data.
- The real DB is still at 0008 and untouched.

**New modules and commands.**
- `data/corporate_actions.py`: user-supplied actions with a declared coverage window.
  - Split-type factors are applied in derived series only, never to stored bars, and only
    for ex-dates on or before the last bar used.
  - An unknown factor restarts the derived series.
- `data/manifest.py`:
  - per-series provenance, coverage, timestamps, adjustment basis, source sha256, calendar
    versions, corrections, action coverage, point-in-time label, eligibility blockers;
  - a content digest that excludes ingestion times and ids.
- `data/quality.py`: gaps, unverified days, duplicate rejections, corrections, stale and
  repeated bars, outliers, zero volume, possible unrecorded corporate actions, rejections.
- Evaluation:
  - runs record the manifest digest as `data_version`, plus a `dataset` block;
  - `evaluate run --validated` uses only eligible series and exits 11 (BLOCKED) if none;
  - the run note now reflects the data actually used.
- CLI: `data import-actions`, `data actions`, `data manifest [--out]`, `data quality`.
- `docs/datasets.md` documents all of this, including crypto venue and quote handling and
  how to supply authorised data.

**Evidence.**
- Full suite: 382 passed in 20.20s (347 before; 35 new). By file:
  - `tests/test_datasets.py`: 23 tests;
  - `tests/test_corporate_actions_engine.py`: 12 tests, which fail by name with the change
    reverted (negative control run by the subagent);
  - `tests/test_data.py`, `tests/test_manual_import.py`: updated for the declaration and
    correction semantics.
- Reproducibility: the same CSV imported into two separate databases at different times
  gives the same digest; one changed price changes it. Re-importing a file is idempotent.
- Manifest on the copy of the real data: 11 series, all synthetic, all blocked ("synthetic
  fixture data: not market prices"), none point-in-time. Digest `d2cda141…`.
- Quality report on the same copy: fixture gaps listed (e.g. BTC/USDT 10), no corrections,
  no possible corporate actions.
- Correction to the clean-up report: `inspect-csv` does list rows it would reject (checked:
  "1 would be rejected … inconsistent OHLC").

**Limits and open decisions.**
- No eligible real data exists, so a validated evaluation is BLOCKED today. Nothing here
  shows market skill.
- Corrections are recorded, not applied; there is no derived "corrected" series yet.
- An outcome resolved before an action is recorded is not revisited (outcomes are immutable).
- Crypto forks, airdrops and redenominations are not modelled.
- Point-in-time suitability needs bars stored within 36h of their close, so manual
  backfills never qualify.
- Model promotion is not yet gated on dataset eligibility; left for the evaluation-harness
  milestone, which owns promotion policy.


## Atlas directive (2026-12-12, branch `feature/atlas-directive`)

Directive: `info/ATLAS_DIRECTIVE.md`. Guide: `docs/atlas.md`. Commits on top of 66b08db:
97565cc (foundation), 7d656e1 (CLI, discovery job), e122793 (dashboard, app, selection sel-2),
plus the documentation commit that adds this section. Committed locally; not pushed.

### Delivered
- **Data:** Hyperliquid public Info API adapter (default provider). It covers main-dex
  crypto perps and HIP-3 markets, with identities, quotes labelled live/delayed/stale/
  unavailable, and rate-limit spacing. trade.xyz identities come from its specification
  index (126 markets, snapshot script). The HLXYZ calendar (UTC weekdays, NYSE holidays
  excluded) means weekend oracle candles are never stored. CoinGecko is used for name
  checks with attribution. Tiingo is gated on a Power plan. Legend stays inactive.
- **Groups:** migration 0013 adds `watch_group` (personal 40 / atlas 10), with caps in the
  repository and in triggers. The owner-list allocation is reported and never silently
  dropped. Atlas selection follows rules sel-2: documented weights, turnover control, a
  reason per decision that names its drivers, a full history, reservations for undecided
  owner entries, and auto-management only by owner opt-in.
- **Research states:** BUY/SELL/HOLD/NO ACTION for users, with STRONG_* kept internal. Colour
  appears only for validated states. "NOT CALIBRATED" is shown instead of a number.
  trade.xyz horizons count sessions.
- **Notifications:** validated BUY/SELL only, with a runtime on/off switch, per-asset mutes,
  stale and expired forecasts skipped, a recorded permission status, a notification centre
  with unread count, and a test notification.
- **UI:** Overview / Markets / Intelligence / Performance / Settings, notification centre and
  compare view. Every button is a working POST action protected by a token and loopback
  Host/Origin checks. Charts draw stored data only.
- **App:** `macos/Atlas` (Swift, AppKit + WKWebView, universal binary, ad hoc signed). It runs
  its own dashboard process on a free loopback port and stops it on quit, SIGTERM or crash.
  It has a native menu (⌘1–⌘6, ⌘F, ⌘R).
- **Service:** daily discovery job. The LaunchAgent install, run and uninstall cycle was
  verified on macOS 14.
- **Trader research:** `traders fetch ADDRESS`. Public Hyperliquid fills are rebuilt into round
  trips and given a descriptive study. Nothing is ranked or copied.
- **OSS review:** TradingAgents REJECT, OpenBB DEFER, GS Quant PARTIALLY REUSE (conventions
  only). See `docs/integrations/oss-evaluation.md`.

### Live checks (scratch data directory, real network, 2026-12-12)
| Check | Result |
|---|---|
| `allocation resolve` | 41 entries → 37 distinct instruments; 3 need a decision (MSRT, SPACEX, AMIS); SOLANA = alias of SOL |
| `allocation confirm --approve` | 37 added to the personal group |
| `data ingest` (hyperliquid) | 37 instruments, 13,919 bars, 0 rejected, 43 s |
| `data quotes` | 37 live; trade.xyz quotes labelled "venue internal oracle (underlying market closed)" on Saturday |
| `analyze` | 185 forecasts, all NO ACTION (no promoted model; correct) |
| `atlas select` (sel-1) | **defect found:** 11 trade.xyz markets rejected for holiday-weekend "gaps"; fixed in sel-2 |
| `atlas select` (sel-2) | 322 markets → 22 eligible → 10 proposed; markets reserved for MSRT/SPACEX excluded |
| `evaluate run --class crypto --validated` h1 | accuracy 0.501 (CI 0.482–0.520) vs class-frequency baseline 0.530 on matched samples, delta −0.028 |
| same, h5 | 0.548 vs baseline 0.604, delta −0.056 |
| `models promote` (dry run) | blocked: "improvement over best baseline below declared minimum" |

The model has **no demonstrated edge** on this data, so strong states correctly stay
disabled. The data is backfilled, so it is not point-in-time; the evaluation note says so.

### macOS verification (macOS 14.8 VM, Intel)
- `macos/build-app.sh` builds a universal Atlas.app with no compiler warnings, and
  `codesign -dv` shows the bundle id com.projectatlas.app.
- The app opened, started its dashboard and loaded the pages. ⌘5 navigation worked. The
  "Send a test notification" POST from inside the app was delivered (permission →
  allowed).
- Lifecycle: after SIGTERM, SIGKILL and relaunch, no stray dashboard process remained. The
  first build had left one; fixed with a parent watchdog plus SIGTERM handling.
- LaunchAgent: `service install --approve` led to launchd running the service with a tick
  and no failures. `service uninstall` unloaded it.
- **Not verified:** Apple-silicon hardware (the arm64 slice was built but not run), and a
  login/logout cycle.

### Measured resources (`docs/benchmarks/2026-12-12-atlas-macos14-vm.json`)
On the macOS VM, one full service tick including daily discovery used 0.49 s of CPU and
36.6 MB peak memory; its 86 s of wall time is rate-limit spacing. The service under launchd
used 26 MB, the dashboard 32 MB, and Atlas.app 48 MB plus WebKit helpers (about 13–55 MB
each). The target M4 Pro was not available for measurement.

### Owner decisions needed
1. The list has **41 entries, not 40**. Remove one, or accept 37 distinct instruments plus decisions.
2. **MSRT**: no market matches. Did you mean xyz:MSTR (MicroStrategy)? Other similar
   tickers: xyz:MSFT, HMSTR.
3. **SPACEX**: only a delisted Ventuals market matches. Use xyz:SPCX (trade.xyz, "Converted"
   to the listed-stock perp), or remove it.
4. **AMIS**: no match. Closest live ticker km:XIAOMI. Which instrument did you mean?
5. **SOLANA** is the same instrument as SOL and is counted once. Confirm, or name another.
6. **ZETA**: the Hyperliquid market is ZetaChain (crypto). Zeta Global (NYSE) is not listed.
7. **Terms:** Hyperliquid's Interface terms exclude US and Ontario persons, and Legend's
   trading features exclude the US. Decide whether you are affected before relying on the data.
8. **Tiingo:** listed stocks need a Power plan if you want exchange data in addition to
   trade.xyz perps.
9. **Atlas auto-management:** off by default. Turn it on to let the service apply each daily
   selection to the Atlas group.

### Remaining limitations
- No model passes promotion on current data, so no BUY/SELL can appear until one does.
- trade.xyz commodity, index and non-US markets use the NYSE weekday calendar as an
  approximation.
- Notifications go through `osascript`, so macOS lists them under Script Editor rather than
  Atlas.
- The app is signed ad hoc. Gatekeeper may ask once; notarisation needs a developer account.
- The directive's tables were flattened when converted to `info/ATLAS_DIRECTIVE.md`.

---

## Analysis and decision integrity (2026-12-13; isolated implementation worktree)

Implemented on `timothyphilipglover-cmd-atlas-analysis-engine`, based on `1abec16`
(`feature/atlas-directive`). No normal Atlas database was opened or modified. Existing
migrations remain unchanged; migration `0014_decision_state` adds a user-facing forecast
decision without rewriting historical rows (`LEGACY` preserves unknown historical
eligibility).

- Forecasts now store `INSUFFICIENT_DATA` as the decision when inputs are missing,
  synthetic anywhere in the analyzed series, stale, critically incomplete, calendar
  unverified, mismatched with the latest completed session, critically feature-incomplete,
  or flagged for an outlier. They abstain, suppress calibrated probabilities, and retain a
  precise reason plus provider, freshness, status, and provenance. Fixture/synthetic
  observations remain available for demonstration and evaluation experiments, but cannot
  produce real-analysis alerts or rank as opportunities.
- Forecast reports and dashboard pages surface the decision state, source, freshness,
  analysis time and reason. Overview counts insufficient data explicitly; opportunities
  exclude legacy and ineligible rows, and display a transparent six-component relative
  ranking (not a probability or confidence score). Service status checks the actual
  OS-level service lock separately from pause state and reports LaunchAgent installation.
- Technical feature groups are included in decisions and the dashboard exposes the
  technical/quantitative module assessments. Quantitative disagreement can veto a signal
  but is not counted as independent support. Research and feature annualisation and
  peer groups use instrument type and venue calendars; cash stock/ETF, crypto spot/perps,
  and HLXYZ equity/ETF perps remain distinct.
- Walk-forward evaluation, purging, validation-only calibration, held-out tests and manual
  model approval remain in place. Promotion additionally requires a validated, eligible,
  point-in-time-suitable, nonsynthetic dataset. No model was promoted.
- User guide updated at `docs/atlas.md`.

### Verification
- Focused analysis/migration/research/evaluation/service/UI suites passed after the final
  data-eligibility changes.
- Full suite: `.venv/bin/python -m pytest -o addopts='' -q` → **461 passed in 27.44s**.
- The eleven previously reported synthetic instruments were checked together in an isolated
  test database: 55 forecasts (11 × 5 horizons), all `INSUFFICIENT_DATA`, abstaining, with
  no probabilities and synthetic provenance retained.
- Native UI build: `macos/build-app.sh` succeeded. The local Xcode tools emitted linker
  warnings that the x86_64 compatibility-pack archive lacks that architecture; the
  universal app was nevertheless produced. No install or app launch was performed.

### Remaining limitations and operation
- No model currently qualifies for promotion and the data providers/coverage/terms are not
  sufficient to claim comprehensive real-market stock or cash-crypto coverage. Fixtures
  are synthetic demos only; do not infer real signals from them.
- Calendar availability is venue-specific and unverified periods intentionally abstain.
- On a configured and permitted dataset, run `bin/atlas analyze`, then
  `bin/atlas evaluate run --class stock --horizon 1 --validated` and/or
  `bin/atlas evaluate run --class crypto --horizon 1 --validated`. Inspect
  `bin/atlas evaluate results` and `bin/atlas models list`; `bin/atlas models promote`
  without `--approve` is a dry run. Promotion requires that the existing stored metrics,
  dataset checks, and explicit human approval all pass. No automatic promotion or execution
  path was added.

### Independent review follow-up
- Legacy forecasts now remain visibly `LEGACY` in dashboard, history, alerts, and CLI;
  their historical `research_state` values are preserved but cannot be treated as current
  actionable decisions.
- Research-candidate screening now requires the forecast's explicit data-eligibility
  result and nonsynthetic data. This closes a queue leak where synthetic instruments could
  otherwise appear as research candidates despite forecast abstention.
- Verification after these corrections: **464 tests passed**. `macos/build-app.sh`
  succeeded with the existing non-fatal x86_64 compatibility-pack warning. No normal
  Atlas database was accessed or modified.
