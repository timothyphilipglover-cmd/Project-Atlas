"""Measure idle and 50-fixture-asset workloads (memory, CPU, latency, queues, request counts).

Usage:  PYTHONPATH=src .venv/bin/python scripts/bench.py [--out docs/benchmarks/run.json]

Uses a throwaway data directory and synthetic fixture assets only. Results describe
THIS machine; they say nothing about other hardware.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def rss_mb() -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True).stdout
    return round(int(out.strip()) / 1024, 1)


def peak_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)  # bytes on macOS, KiB on Linux


def measure(results: dict, name: str, fn):
    w0, c0 = time.perf_counter(), time.process_time()
    value = fn()
    results[name] = {"wall_s": round(time.perf_counter() - w0, 3), "cpu_s": round(time.process_time() - c0, 3),
                     "rss_mb_after": rss_mb()}
    return value


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()

    res: dict = {"phases": {}}
    phases = res["phases"]
    res["rss_mb_python_start"] = rss_mb()

    from market_intelligence import __version__
    from market_intelligence.clock import FixedClock
    from market_intelligence.config import Config
    from market_intelligence.db import connect, migrate_database
    from market_intelligence.paths import db_path
    from market_intelligence.registry import AssetRepository, AssetSpec
    from market_intelligence.service import health
    from market_intelligence.service.scheduler import Service
    from market_intelligence.ui.server import Dashboard

    res["rss_mb_after_imports"] = rss_mb()
    data_dir = Path(tempfile.mkdtemp(prefix="mi-bench-"))
    (data_dir / "logs").mkdir()
    cfg = Config.defaults()
    now = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)

    class Clock(FixedClock):
        def __init__(self, at):
            self.at = at

        def now(self):
            return self.at

    clock = Clock(now)

    class NullNotifier:
        def send(self, title, body):
            pass

    conn = connect(db_path(data_dir))
    measure(phases, "migrate", lambda: migrate_database(conn))
    repo = AssetRepository(conn, max_assets=50)
    specs = ([AssetSpec("stock", "XNAS", f"FXS{i:02d}", "USD", name="bench stock", source="fixture") for i in range(25)]
             + [AssetSpec("crypto", "COINBASE", f"FXC{i:02d}", "USD", name="bench coin", source="fixture")
                for i in range(25)])
    measure(phases, "register_50_assets", lambda: repo.add_many(specs, approve=True))
    assert repo.count_active() == 50

    # Default config: bounded batches of `assets_per_tick` (10) assets, round-robin.
    svc = Service(conn, cfg, clock, notifier=NullNotifier(), sleep=lambda s: None,
                  reduce_check=lambda c: (False, ""))
    tick1 = measure(phases, "tick_1 default batch (10 assets: ingest+outcomes+analysis+alerts, cold)",
                    svc.run_once)
    res["tick_1_actions"] = {k: str(v) for k, v in tick1.get("actions", {}).items()}

    clock.at = now + timedelta(minutes=1)
    measure(phases, "idle_tick (nothing due)", svc.run_once)
    idle = []
    for _ in range(20):
        clock.at += timedelta(seconds=30)
        w0 = time.perf_counter()
        svc.run_once()
        idle.append(time.perf_counter() - w0)
    res["idle_tick_ms_median"] = round(sorted(idle)[len(idle) // 2] * 1000, 2)

    # Round-robin: how many due ticks until every one of the 50 assets has data.
    ticks = 1
    while conn.execute("SELECT count(DISTINCT asset_id) FROM observations").fetchone()[0] < 50 and ticks < 20:
        clock.at += timedelta(minutes=cfg.service.ingest_interval_minutes)
        svc.run_once()
        ticks += 1
    res["ticks_to_cover_50_assets"] = ticks

    # Worst case: all 50 assets in ONE tick (service.assets_per_tick = 50).
    full_cfg = dataclasses.replace(cfg, service=dataclasses.replace(cfg.service, assets_per_tick=50))
    full = Service(conn, full_cfg, clock, notifier=NullNotifier(), sleep=lambda s: None,
                   reduce_check=lambda c: (False, ""))
    clock.at = now + timedelta(days=1)
    t = measure(phases, "full_tick_50_assets (next day: incremental ingest + analysis of all 50)", full.run_once)
    res["full_tick_actions"] = {k: str(v) for k, v in t.get("actions", {}).items()}
    clock.at = now + timedelta(days=2)
    from market_intelligence.forecasts.engine import AnalysisSettings, analyze
    from market_intelligence.registry import AssetKey

    keys = [AssetKey.from_id(r[0]) for r in conn.execute("SELECT asset_id FROM assets WHERE status='active'")]
    measure(phases, "analysis_only_50_assets (5 horizons each)",
            lambda: analyze(conn, keys, clock.at, AnalysisSettings.from_config(cfg)))

    dash = Dashboard(data_dir, cfg, clock)
    c2 = dash.conn()
    measure(phases, "dashboard_overview_render", lambda: dash.overview(c2))
    measure(phases, "dashboard_asset_render", lambda: dash.asset(c2, "stock:XNAS:FXS00:USD"))  # has data after full tick
    measure(phases, "dashboard_accuracy_render", lambda: dash.accuracy(c2))
    c2.close()

    snap = health.snapshot(conn, data_dir, cfg)
    res["queues"] = snap["queues"]
    res["providers"] = snap["providers"]
    res["counts"] = snap["counts"]
    res["db_mb"] = round(sum(p.stat().st_size for p in data_dir.glob("market_intelligence.db*")) / 1e6, 2)
    res["peak_rss_mb"] = peak_mb()
    res["environment"] = {
        "version": __version__, "python": platform.python_version(), "macos": platform.mac_ver()[0],
        "machine": platform.machine(),
        "chip": subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                               text=True).stdout.strip(),
        "memory_gb": round(int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True,
                                              text=True).stdout) / 2**30, 1),
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "optional_inference": "not measured (Ollama/Claude disabled)",
        "data": "50 synthetic fixture assets; no network",
    }
    conn.close()
    text = json.dumps(res, indent=2, default=str)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
