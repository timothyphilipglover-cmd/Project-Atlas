# PROJECT_STATE — Market Intelligence

_Last updated: 2026-12-12 · audit remediation (A2, A3, A5–A9, UI SQL) · uncommitted_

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

## Audit remediation — A2, A3, A5–A9 and UI SQL (2026-12-12, uncommitted)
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
