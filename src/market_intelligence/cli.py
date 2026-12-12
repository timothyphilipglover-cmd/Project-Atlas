"""`mi` command-line interface (research / simulation only).

Global options go before the subcommand:  mi --data-dir /tmp/mi asset list
"""

from __future__ import annotations

import argparse
import json
import logging
import platform
import subprocess
import sys
from pathlib import Path

from . import RESEARCH_DISCLAIMER, __version__
from .clock import Clock, FixedClock, parse_utc
from .config import Config
from .db import connect
from .db.migrate import MigrationRunner
from .errors import (
    ApprovalRequired,
    AssetNotFound,
    ConfigError,
    DatasetBlocked,
    DuplicateAssetError,
    InvalidAssetError,
    MigrationError,
    WatchlistLimitError,
)
from .fixtures import SAMPLE_ASSETS, read_asset_fixture
from .logging_setup import configure_logging
from .paths import db_path, resolve_data_dir
from .registry import ASSET_CLASSES, AssetRepository, AssetSpec

EXIT = {
    "ok": 0,
    "usage": 2,
    "approval": 3,
    "config": 4,
    "limit": 5,
    "duplicate": 6,
    "invalid": 7,
    "migration": 8,
    "not_found": 9,
    "storage": 10,
    "provider": 11,
    "data": 11,
}

_ERROR_CODES = [
    (ApprovalRequired, "approval"),
    (ConfigError, "config"),
    (WatchlistLimitError, "limit"),
    (DuplicateAssetError, "duplicate"),
    (InvalidAssetError, "invalid"),
    (MigrationError, "migration"),
    (AssetNotFound, "not_found"),
    (DatasetBlocked, "data"),
]

log = logging.getLogger("market_intelligence.cli")


class Context:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.config = Config.discover(args.config)
        self.data_dir = resolve_data_dir(self.config.data.dir or None, override=args.data_dir)
        self.db_file = db_path(self.data_dir)
        self.clock: Clock = FixedClock(parse_utc(args.as_of)) if args.as_of else Clock()
        configure_logging(
            self.config.logging.level, self.config.logging.json, self.config.logging.redact,
            self.data_dir,
        )
        self._conn = None

    @property
    def conn(self):
        """Open the database, applying any pending migrations (idempotent)."""
        if self._conn is None:
            self._conn = connect(self.db_file)
            applied = MigrationRunner(self._conn).migrate()
            if applied:
                log.info("applied migrations %s", applied)
        return self._conn

    def emit(self, payload, text: str) -> None:
        _emit(self, payload, text)

    def repo(self) -> AssetRepository:
        return AssetRepository(self.conn, max_assets=self.config.watchlist.max_assets)

    def close(self):
        if self._conn is not None:
            self._conn.close()


def _emit(ctx: Context, payload, text: str) -> None:
    print(json.dumps(payload, indent=2) if ctx.args.json else text)


def _asset_line(a) -> str:
    name = f"  {a.name}" if a.name else ""
    flag = "" if a.status == "active" else f"  [{a.status}]"
    return f"{a.asset_id:<32} {a.asset_class:<6} {a.source:<7}{name}{flag}"


# -- commands --------------------------------------------------------------------

def cmd_doctor(ctx: Context) -> int:
    status = MigrationRunner(ctx.conn).status()
    repo = ctx.repo()
    info = {
        "version": __version__,
        "mode": "research/simulation only",
        "python": platform.python_version(),
        "macos": platform.mac_ver()[0] or "n/a",
        "machine": platform.machine(),
        "chip": _sysctl("machdep.cpu.brand_string"),
        "memory_gb": _memory_gb(),
        "config": str(ctx.config.source) if ctx.config.source else "built-in defaults",
        "data_dir": str(ctx.data_dir),
        "database": str(ctx.db_file),
        "migrations": {s.version: s.state for s in status},
        "active_assets": repo.count_active(),
        "max_assets": ctx.config.watchlist.max_assets,
        "providers": list(ctx.config.providers.enabled),
        "alerts_enabled": ctx.config.alerts.enabled,
    }
    text = "\n".join(
        [RESEARCH_DISCLAIMER, ""]
        + [f"{k.replace('_', ' '):<15} {v}" for k, v in info.items()]
    )
    _emit(ctx, info, text)
    return EXIT["ok"]


def cmd_config_validate(ctx: Context) -> int:
    src = str(ctx.config.source) if ctx.config.source else "built-in defaults"
    _emit(ctx, {"valid": True, "source": src}, f"config OK ({src})")
    return EXIT["ok"]


def cmd_db_migrate(ctx: Context) -> int:
    ctx._conn = connect(ctx.db_file)
    applied = MigrationRunner(ctx._conn).migrate()
    _emit(ctx, {"applied": applied},
          f"applied: {', '.join(applied)}" if applied else "database up to date")
    return EXIT["ok"]


def cmd_db_status(ctx: Context) -> int:
    ctx._conn = connect(ctx.db_file)  # report without migrating
    status = MigrationRunner(ctx._conn).status()
    _emit(
        ctx,
        [s.__dict__ for s in status],
        "\n".join(f"{s.version} {s.name:<20} {s.state:<9} {s.applied_at or ''}" for s in status)
        or "no migrations",
    )
    return EXIT["ok"]

def cmd_db_backup(ctx: Context) -> int:
    from .db.backup import create_backup

    ctx.conn  # ensure migrated before snapshotting
    dest = Path(ctx.args.out) if ctx.args.out else ctx.data_dir / "backups"
    res = create_backup(ctx.db_file, dest, ctx.clock.now())
    _emit(ctx, res, f"backup written: {res['path']} ({res['bytes']} bytes, sha256 {res['sha256'][:12]}…, "
                    f"integrity {res['integrity']})")
    return EXIT["ok"]


def cmd_db_verify(ctx: Context) -> int:
    from .db.backup import verify_backup

    res = verify_backup(Path(ctx.args.file))
    _emit(ctx, res, f"backup OK: integrity {res['integrity']}, manifest {res['manifest']}, "
                    f"migrations {', '.join(res['migrations'])}, counts {res['counts']}")
    return EXIT["ok"]


def cmd_db_restore(ctx: Context) -> int:
    from .db.backup import restore_backup
    from .service.health import AlreadyRunning, ServiceLock

    lock = ServiceLock(ctx.data_dir / "service.lock")
    try:
        lock.acquire()  # held for the whole restore so the service cannot start mid-copy
    except AlreadyRunning:
        print("error: the background service is running; stop it (Ctrl-C the "
              "service run, or mi service uninstall) before restoring", file=sys.stderr)
        return 12
    try:
        res = restore_backup(ctx.db_file, Path(ctx.args.file), ctx.data_dir / "backups",
                             ctx.clock.now(), approve=ctx.args.approve, service_running=False)
    finally:
        lock.release()
    _emit(ctx, res, f"restored from {res['restored_from']}; previous database saved as "
                    f"{res['safety_backup']}; counts {res['counts']}")
    return EXIT["ok"]



def cmd_asset_list(ctx: Context) -> int:
    repo = ctx.repo()
    assets = repo.list(asset_class=ctx.args.asset_class, include_removed=ctx.args.all)
    footer = f"\n{repo.count_active()}/{repo.max_assets} active (stocks + crypto combined)"
    _emit(ctx, [a.to_dict() for a in assets],
          ("\n".join(_asset_line(a) for a in assets) or "watchlist is empty") + footer)
    return EXIT["ok"]


def cmd_asset_show(ctx: Context) -> int:
    a = ctx.repo().get(ctx.args.asset_id)
    _emit(ctx, a.to_dict(), "\n".join(f"{k:<16} {v}" for k, v in a.to_dict().items()))
    return EXIT["ok"]


def cmd_asset_add(ctx: Context) -> int:
    a = ctx.args
    spec = AssetSpec(a.asset_class, a.venue, a.symbol, a.quote, name=a.name)
    key = spec.key  # validate before asking for approval
    if not a.approve:
        print(f"Would add {key.asset_id}. Re-run with --approve to confirm.", file=sys.stderr)
        return EXIT["approval"]
    result = ctx.repo().add(spec, approve=True)
    log.info("asset %s %s", result.action, key.asset_id)
    _emit(ctx, {"action": result.action, "asset": result.asset.to_dict()},
          f"{result.action}: {key.asset_id}")
    return EXIT["ok"]


def cmd_asset_remove(ctx: Context) -> int:
    a = ctx.repo().remove(ctx.args.asset_id)
    log.info("asset removed %s", a.asset_id)
    _emit(ctx, {"action": "removed", "asset": a.to_dict()}, f"removed: {a.asset_id}")
    return EXIT["ok"]


def cmd_fixtures_load(ctx: Context) -> int:
    path = Path(ctx.args.file) if ctx.args.file else SAMPLE_ASSETS
    specs = read_asset_fixture(path)
    if not ctx.args.approve:
        ids = "\n".join(f"  {s.key.asset_id}" for s in specs)
        print(f"Would add {len(specs)} fixture assets:\n{ids}\nRe-run with --approve to confirm.",
              file=sys.stderr)
        return EXIT["approval"]
    results = ctx.repo().add_many(specs, approve=True)
    counts: dict[str, int] = {}
    for r in results:
        counts[r.action] = counts.get(r.action, 0) + 1
    log.info("fixtures loaded from %s: %s", path.name, counts)
    _emit(ctx, {"file": str(path), "results": counts},
          f"fixtures loaded from {path.name}: "
          + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
    return EXIT["ok"]


# -- helpers ---------------------------------------------------------------------

def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True,
                              timeout=2).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _memory_gb() -> str:
    raw = _sysctl("hw.memsize")
    return f"{int(raw) / 2**30:.0f}" if raw.isdigit() else "unknown"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mi", description=f"Market Intelligence. {RESEARCH_DISCLAIMER}")
    p.add_argument("--config", help="path to config TOML (default: $MI_CONFIG, ./config/config.toml)")
    p.add_argument("--data-dir", help="data directory (default: $MI_DATA_DIR or Application Support)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--as-of", help="replay clock, UTC ISO time (e.g. 2025-06-30T23:00:00Z)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="show environment, storage and watchlist health").set_defaults(fn=cmd_doctor)

    cfg = sub.add_parser("config", help="configuration").add_subparsers(dest="sub", required=True)
    cfg.add_parser("validate").set_defaults(fn=cmd_config_validate)

    db = sub.add_parser("db", help="database").add_subparsers(dest="sub", required=True)
    db.add_parser("migrate").set_defaults(fn=cmd_db_migrate)
    db.add_parser("status").set_defaults(fn=cmd_db_status)
    bk = db.add_parser("backup", help="consistent online backup with checksum manifest")
    bk.add_argument("--out", help="directory (default: <data dir>/backups)")
    bk.set_defaults(fn=cmd_db_backup)
    vf = db.add_parser("verify", help="verify a backup file without restoring it")
    vf.add_argument("file")
    vf.set_defaults(fn=cmd_db_verify)
    rs = db.add_parser("restore", help="verify then restore a backup (requires --approve)")
    rs.add_argument("file")
    rs.add_argument("--approve", action="store_true")
    rs.set_defaults(fn=cmd_db_restore)

    asset = sub.add_parser("asset", help="watchlist (max 50 stocks + crypto combined)")
    asub = asset.add_subparsers(dest="sub", required=True)
    ls = asub.add_parser("list")
    ls.add_argument("--class", dest="asset_class", choices=ASSET_CLASSES)
    ls.add_argument("--all", action="store_true", help="include removed assets")
    ls.set_defaults(fn=cmd_asset_list)
    show = asub.add_parser("show")
    show.add_argument("asset_id", help="e.g. stock:XNAS:AAPL:USD")
    show.set_defaults(fn=cmd_asset_show)
    add = asub.add_parser("add", help="add an asset (requires --approve)")
    add.add_argument("asset_class", help="stock | crypto")
    add.add_argument("venue", help="exchange MIC (XNAS) or crypto venue (COINBASE)")
    add.add_argument("symbol")
    add.add_argument("quote", help="quote currency, e.g. USD, EUR, USDT")
    add.add_argument("--name")
    add.add_argument("--approve", action="store_true", help="explicitly approve this addition")
    add.set_defaults(fn=cmd_asset_add)
    rm = asub.add_parser("remove")
    rm.add_argument("asset_id")
    rm.set_defaults(fn=cmd_asset_remove)

    fx = sub.add_parser("fixtures", help="offline demo data").add_subparsers(dest="sub", required=True)
    load = fx.add_parser("load", help="add fixture assets to the watchlist (requires --approve)")
    load.add_argument("--file", help=f"CSV file (default: {SAMPLE_ASSETS.name})")
    load.add_argument("--approve", action="store_true")
    load.set_defaults(fn=cmd_fixtures_load)
    from . import cli_data, cli_eval, cli_forecast, cli_research, cli_service

    cli_data.register(sub)
    cli_forecast.register(sub)
    cli_eval.register(sub)
    cli_research.register(sub)
    cli_service.register(sub)
    from . import cli_ui

    cli_ui.register(sub)
    from . import cli_atlas

    cli_atlas.register(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse usage errors / --help
        return int(exc.code or 0)
    ctx = None
    try:
        ctx = Context(args)
        return args.fn(ctx)
    except tuple(cls for cls, _ in _ERROR_CODES) as exc:
        code = next(EXIT[name] for cls, name in _ERROR_CODES if isinstance(exc, cls))
        log.warning("%s: %s", type(exc).__name__, exc)
        print(f"error: {exc}", file=sys.stderr)
        return code
    except OSError as exc:  # e.g. unwritable --data-dir
        print(f"error: storage: {exc}", file=sys.stderr)
        return EXIT["storage"]
    finally:
        if ctx is not None:
            ctx.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
