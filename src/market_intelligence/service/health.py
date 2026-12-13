"""Single-instance lock and health measurements."""

from __future__ import annotations

import errno
import fcntl
import os
import re
import resource
import sqlite3
import subprocess
from pathlib import Path

from ..clock import utc_iso


class AlreadyRunning(RuntimeError):
    """Another service instance holds the lock."""


class ServiceLock:
    """flock-based lock; the kernel releases it if the process dies, so a
    crashed run never leaves the service permanently blocked."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh = None

    def acquire(self) -> "ServiceLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise AlreadyRunning(f"service already running (lock {self.path})") from None
            raise
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()

    @property
    def held(self) -> bool:
        return self._fh is not None


def _run(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def memory_rss_mb() -> float:
    rss = _run(["ps", "-o", "rss=", "-p", str(os.getpid())]).strip()
    return round(int(rss) / 1024, 1) if rss.isdigit() else round(resource.getrusage(
        resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024, 1)


def battery_state() -> dict:
    out = _run(["pmset", "-g", "batt"])
    m = re.search(r"(\d{1,3})%;\s*([a-z ]+);", out)
    if not m:
        return {"percent": None, "charging": None, "on_battery": None}
    percent, state = int(m.group(1)), m.group(2).strip()
    return {"percent": percent, "charging": "charging" in state or "charged" in state,
            "on_battery": "discharging" in state}


def memory_pressure_level() -> str:
    out = _run(["memory_pressure"], timeout=5)
    m = re.search(r"System-wide memory free percentage:\s*(\d+)%", out)
    if not m:
        return "unknown"
    free = int(m.group(1))
    return "critical" if free < 10 else "warning" if free < 25 else "normal"


def service_running(lock_path: Path) -> bool:
    """Check the service's OS lock without rewriting its PID or creating a lock file."""
    try:
        fh = open(lock_path, "r+", encoding="utf-8")
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return True
            raise
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        fh.close()


def should_reduce(config, battery=battery_state, pressure=memory_pressure_level) -> tuple[bool, str]:
    b = battery()
    if config.reduce_on_battery and b.get("on_battery") and (b.get("percent") or 100) < 25:
        return True, f"battery {b['percent']}% on battery"
    p = pressure()
    if config.reduce_on_memory_pressure and p == "critical":
        return True, f"memory pressure {p}"
    return False, ""


def snapshot(conn: sqlite3.Connection, data_dir: Path, config) -> dict:
    from .launchagent import status as launchagent_status

    state = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM service_state")}
    providers = [dict(r) for r in conn.execute(
        "SELECT provider, status, last_success_at, last_error, consecutive_failures, requests_total"
        " FROM provider_state ORDER BY provider")]
    queues = {
        "ai_jobs": conn.execute("SELECT count(*) FROM ai_jobs WHERE status IN ('queued','running')").fetchone()[0],
        "research_candidates": conn.execute(
            "SELECT count(*) FROM research_candidates WHERE status='queued'").fetchone()[0],
    }
    counts = {
        "forecasts": conn.execute("SELECT count(*) FROM forecasts").fetchone()[0],
        "alerts": conn.execute("SELECT count(*) FROM alerts").fetchone()[0],
        "observations": conn.execute("SELECT count(*) FROM observations").fetchone()[0],
        "assets_active": conn.execute("SELECT count(*) FROM assets WHERE status='active'").fetchone()[0],
    }
    load = os.getloadavg() if hasattr(os, "getloadavg") else (None, None, None)
    return {
        "generated_at": utc_iso(__import__("datetime").datetime.now(__import__("datetime").timezone.utc)),
        "last_tick": state.get("last_tick"),
        # Runs started from the CLI or dashboard count too, not only the service's own ticks.
        "last_ingest": max(filter(None, (state.get("last_ingest"), conn.execute(
            "SELECT max(finished_at) FROM ingest_runs WHERE status IN ('ok','partial')").fetchone()[0])),
            default=None),
        "last_analysis": max(filter(None, (state.get("last_analysis"), conn.execute(
            "SELECT max(created_at) FROM analysis_runs WHERE kind <> 'backtest'").fetchone()[0])), default=None),
        "last_outcomes": state.get("last_outcomes"),
        "last_alerts": state.get("last_alerts"),
        "last_discovery": max(filter(None, (state.get("last_discovery"), conn.execute(
            "SELECT max(created_at) FROM atlas_selection_runs").fetchone()[0])), default=None),
        "paused": state.get("paused") == "1",
        "running": service_running(Path(data_dir) / "service.lock"),
        "launchagent": launchagent_status(),
        "failures": {k[len("failures_"):]: int(v) for k, v in state.items() if k.startswith("failures_")},
        "providers": providers, "queues": queues, "counts": counts,
        "resources": {"rss_mb": memory_rss_mb(), "load_avg": [round(x, 2) for x in load if x is not None],
                      "battery": battery_state()},
        "alerts_enabled": _alerts_on(conn, config),
        "data_dir": str(data_dir),
    }


def _alerts_on(conn, config) -> bool:
    from ..alerts.engine import AlertConfig, alerts_enabled

    return alerts_enabled(conn, AlertConfig(config.alerts.enabled))
