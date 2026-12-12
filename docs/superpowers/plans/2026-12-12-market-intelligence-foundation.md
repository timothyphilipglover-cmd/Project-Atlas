# Market Intelligence — Foundation Implementation Plan

> **For agentic workers:** Execute task-by-task. Steps use checkbox (`- [ ]`) syntax.
> Required sub-skill: `superpowers:test-driven-development` per task,
> `superpowers:verification-before-completion` before the final report.

**Goal:** A runnable, offline, research-only foundation: validated configuration,
structured logs, a local data directory, SQLite migrations, and a 50-asset
registry/watchlist with a CLI.

**Architecture:** Single Python package `market_intelligence`, stdlib only at
runtime. A thin CLI (`mi`) talks to a repository layer; the repository owns the
50-asset cap inside a `BEGIN IMMEDIATE` transaction. Migrations are ordered SQL
files shipped inside the package, recorded with checksums so edits are detected.

**Tech Stack:** Python 3.12, `uv`, `sqlite3`, `tomllib`, `argparse`, `logging`,
pytest (dev only).

**Spec:** `Market_Intelligence_Master_Specification_v2 (1).docx` §02–§05, §19, §21–§23.

## Global Constraints

- Research/paper only. No orders, execution credentials, brokerage or exchange
  execution, copy-trading. `config.app.research_only` must be `true`; anything
  else is a hard config error.
- Combined watchlist cap is **50** assets across stocks and crypto. The cap is
  enforced in the database layer, never only in the CLI.
- Stable identifiers: `asset_class:venue:symbol:quote_currency`, upper-cased
  (e.g. `stock:XNAS:AAPL:USD`). Adding is never automatic — `approve` is required.
- Fixtures are labelled synthetic; the app must run with no network.
- Secrets never in config or git; logs redact secret-shaped values.
- No paid services or large dependencies.

## Review Focus

Inputs the spec implies but no requirement names, each with its owning test:

1. A duplicate add of the *same* symbol in a *different* quote currency or venue
   must create a distinct asset, not a duplicate error (`test_repository.py`).
2. Re-adding a previously removed asset must reactivate the row, not violate a
   unique constraint (`test_repository.py`).
3. The 51st add must fail even when a removed asset exists in the table — only
   active assets count toward the cap (`test_watchlist_limit`).
4. A migration file edited after application must be reported, not silently
   accepted (`test_migration_checksum_mismatch`).
5. A config file containing `api_key = "..."` must be rejected at load, so
   secrets cannot reach a repo (`test_config_rejects_secret_keys`).

---

### Task 1: Project shell, config schema, validation

**Files:** `pyproject.toml`, `config/config.example.toml`, `src/market_intelligence/{__init__,errors,config}.py`, `tests/test_config.py`

**Interfaces:**
- `Config.load(path: Path | None) -> Config`; `Config.defaults()`.
- `ConfigError(ValueError)` with `.field` (dotted key) and `.reason`.
- Sections: `app{environment,research_only}`, `data{dir}`,
  `watchlist{max_assets}`, `analysis{horizon_min_days,horizon_max_days,neutral_return_band}`,
  `logging{level,json,redact}`, `providers{enabled}`, `alerts{enabled}`.

- [ ] Step 1: tests — defaults load; `max_assets=51` rejected (field name in message);
  unknown key rejected; `research_only=false` rejected; secret-shaped key rejected;
  `horizon_max_days=0` rejected; valid file round-trips values.
- [ ] Step 2: run `pytest tests/test_config.py -q` → FAIL (module missing).
- [ ] Step 3: implement.
- [ ] Step 4: rerun → PASS.

### Task 2: Paths, data directory, logging with redaction

**Files:** `src/market_intelligence/{paths,logging_setup}.py`, `tests/test_logging.py`

**Interfaces:**
- `resolve_data_dir(configured: str | None) -> Path` — `MI_DATA_DIR` env >
  configured > `~/Library/Application Support/MarketIntelligence`; creates dirs.
- `configure_logging(level, json_mode, redact, data_dir) -> Logger`.
- `RedactionFilter` scrubs `api_key=`, `token:`, bearer strings, 32+ hex runs.

- [ ] Step 1: tests — data dir precedence; log line written to file; `api_key=abc123`
  appears as `api_key=***`; json mode emits one JSON object per line.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: rerun → PASS.

### Task 3: Migrations

**Files:** `src/market_intelligence/db/{__init__,connection,migrate}.py`,
`db/migrations/0001_foundation.sql`, `0002_asset_events.sql`, `tests/test_migrations.py`

**Interfaces:**
- `connect(db_path) -> sqlite3.Connection` with `row_factory=sqlite3.Row`,
  `PRAGMA foreign_keys=ON`, `journal_mode=WAL`.
- `MigrationRunner(conn, migrations_dir).status() -> list[MigrationStatus]`;
  `.migrate() -> list[str]` applied versions; raises `MigrationError` on checksum
  mismatch. `schema_migrations(version TEXT PK, name, checksum, applied_at)`.
- `0001` creates `assets` (PK `asset_id`, unique tuple, CHECKs on class/lengths).
- `0002` creates `asset_events` audit table.

- [ ] Step 1: tests — fresh DB applies 1 then 2 in order; second run applies none;
  checksum tamper raises; status lists both; `assets` rejects bad asset_class.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: rerun → PASS.

### Task 4: Asset registry repository

**Files:** `src/market_intelligence/registry/{__init__,symbols,assets,repository}.py`,
`tests/test_repository.py`

**Interfaces:**
- `AssetKey.parse(class, venue, symbol, quote) -> AssetKey` (`.asset_id`).
- `normalize_symbol(...)` raises `InvalidAssetError(field, value)` for blank,
  `AAPL;DROP`, lowercase→upper, stock `^[A-Z0-9][A-Z0-9.\-]{0,9}$`, crypto
  `^[A-Z0-9]{2,12}$`, venue `^[A-Z0-9]{2,8}$`, quote `^[A-Z]{3}$`.
- `AssetRepository(conn, max_assets=50)`:
  `list(class=None, include_removed=False)`, `get(asset_id)`, `count_active()`,
  `add(..., approve: bool) -> AddResult(action: "added"|"reactivated", asset)`,
  `remove(asset_id) -> Asset`.
- Errors: `ApprovalRequired`, `DuplicateAssetError`, `WatchlistLimitError`,
  `AssetNotFound`.

- [ ] Step 1: tests — persistence across reconnect; duplicate active add rejected;
  same symbol different quote allowed; remove then re-add reactivates; invalid
  symbols rejected with field name; 50 ok, 51st raises; removed rows don't count.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: rerun → PASS.

### Task 5: CLI + fixtures

**Files:** `src/market_intelligence/{cli,__main__}.py`,
`fixtures/assets_sample.csv`, `tests/test_cli.py`,
`tests/fixtures/bad_config.toml`

**Interfaces:** `mi doctor | config validate | db migrate | db status |
asset list|add|remove|show | fixtures load`; global `--config`, `--data-dir`,
`--json`; exit codes 0 ok, 2 usage, 3 approval, 4 config, 5 limit, 6 duplicate,
7 invalid, 8 migration.

- [ ] Step 1: tests — `asset add` without `--approve` exits 3 and writes nothing;
  with `--approve` lists the asset; duplicate exits 6; invalid symbol exits 7;
  `fixtures load` is idempotent; `db migrate` twice is safe; `config validate`
  fails 4 on bad file.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: rerun → PASS.

### Task 6: Docs and state

**Files:** `PROJECT_STATE.md`, `CLAUDE.md`, `README.md`, `.gitignore`

- [ ] Write constraints, commands, module boundaries, test output, limitations.
- [ ] Commit with observed test output recorded.
