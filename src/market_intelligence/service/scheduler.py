"""Bounded background scheduler.

- Each job has a minimum interval; missed ticks collapse into one run (no backlog).
- Job failures retry with exponential backoff (capped) and never stop the loop.
- State is persisted after each job, so a crash or sleep gap resumes safely.
- One instance only (flock); pause/resume/stop are explicit.
- While the Mac sleeps nothing runs; on wake the next tick catches up. This is
  documented, not hidden.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import timedelta

from ..alerts.engine import AlertConfig, evaluate as evaluate_alerts
from ..clock import Clock, parse_utc, utc_iso
from ..data.ingest import ingest, route_assets
from ..evaluation.outcomes import resolve_due
from ..forecasts.engine import AnalysisSettings, analyze
from ..registry import AssetKey
from . import health

log = logging.getLogger(__name__)
JOBS = ("ingest", "outcomes", "analysis", "alerts", "discovery")
MAX_BACKOFF_MIN = 120


class Service:
    def __init__(self, conn: sqlite3.Connection, config, clock: Clock, notifier=None,
                 sleep=time.sleep, reduce_check=health.should_reduce):
        self.conn = conn
        self.config = config
        self.clock = clock
        self.notifier = notifier
        self.sleep = sleep
        self.reduce_check = reduce_check
        self._providers: dict = {}  # provider instances reused across ticks (rate limits, caches)
        self._stop = threading.Event()

    # -- state ---------------------------------------------------------------
    def _state(self) -> dict:
        return {r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM service_state")}

    def _set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO service_state (key, value, updated_at) VALUES (?,?,?)"
            " ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, utc_iso(self.clock.now())))

    def paused(self) -> bool:
        return self._state().get("paused") == "1"

    def pause(self, reason: str = "user") -> None:
        self._set("paused", "1")
        self._set("paused_reason", reason)

    def resume(self) -> None:
        self._set("paused", "0")

    def stop(self) -> None:
        self._stop.set()

    # -- scheduling ----------------------------------------------------------
    def _due(self, job: str, interval_min: int) -> bool:
        state = self._state()
        now = self.clock.now()
        failures = int(state.get(f"failures_{job}", "0"))
        last_key = f"attempt_{job}" if failures else f"last_{job}"
        last = state.get(last_key)
        if not last:
            return True
        try:
            last_dt = parse_utc(last)
        except ValueError:
            return True
        wait = min(interval_min * (2 ** failures), MAX_BACKOFF_MIN) if failures else interval_min
        return now >= last_dt + timedelta(minutes=wait)

    def tick(self, trigger: str = "tick") -> dict:
        if self.paused():
            return {"status": "paused"}
        now = self.clock.now()
        run_id = self.conn.execute(
            "INSERT INTO service_runs (started_at, trigger) VALUES (?,?)", (utc_iso(now), trigger)).lastrowid
        actions: dict = {}
        reduce, why = self.reduce_check(self.config.service)
        sv = self.config.service
        intervals = {"ingest": sv.ingest_interval_minutes, "outcomes": sv.outcomes_interval_minutes,
                     "analysis": sv.analysis_interval_minutes, "alerts": sv.alerts_interval_minutes,
                     "discovery": sv.discovery_interval_minutes}
        self._set("last_tick", utc_iso(now))
        try:
            for job in JOBS:
                if not self._due(job, intervals[job]):
                    continue
                if reduce and job in ("analysis", "discovery"):
                    actions[job] = f"skipped: reduced workload ({why})"
                    continue
                self._set(f"attempt_{job}", utc_iso(now))
                try:
                    result = getattr(self, f"_job_{job}")(now)
                    actions[job] = result
                    self._set(f"last_{job}", utc_iso(self.clock.now()))
                    self._set(f"failures_{job}", "0")
                except Exception as exc:  # keep the loop alive
                    failures = int(self._state().get(f"failures_{job}", "0")) + 1
                    self._set(f"failures_{job}", str(failures))
                    actions[job] = f"error: {type(exc).__name__}: {exc}"
                    log.warning("job %s failed (attempt %s): %s", job, failures, exc)
            self.conn.execute("UPDATE service_runs SET finished_at=?, status='ok', actions_json=? WHERE id=?",
                              (utc_iso(self.clock.now()), _json(actions), run_id))
            return {"status": "ok", "actions": actions, "reduced": bool(reduce)}
        except BaseException as exc:
            self.conn.execute("UPDATE service_runs SET finished_at=?, status=?, error=? WHERE id=?",
                              (utc_iso(self.clock.now()), "interrupted" if isinstance(exc, KeyboardInterrupt)
                               else "failed", str(exc)[:300], run_id))
            raise

    # -- jobs ----------------------------------------------------------------
    def _watchlist(self, job: str = "ingest") -> list[AssetKey]:
        """Next bounded batch for `job`, round-robin over the active watchlist.

        A persisted cursor (`cursor_<job>`) makes successive ticks cover every asset in
        turn, including across restarts, while each tick stays bounded by
        `service.assets_per_tick`.
        """
        n = self.config.service.assets_per_tick
        ids = [r[0] for r in self.conn.execute("SELECT asset_id FROM assets WHERE status='active' ORDER BY asset_id")]
        if not ids:
            return []
        if len(ids) <= n:
            batch = ids
        else:
            cursor = self._state().get(f"cursor_{job}", "")
            start = next((i for i, a in enumerate(ids) if a > cursor), 0)
            batch = (ids[start:] + ids[:start])[:n]
            self._set(f"cursor_{job}", batch[-1])
        return [AssetKey.from_id(a) for a in batch]

    def _job_ingest(self, now) -> str:
        keys = self._watchlist("ingest")
        if not keys:
            return "no assets"
        groups, unrouted = route_assets(self.conn, keys, self.config.providers.enabled, self._providers)
        parts, statuses = [], []
        for provider, batch in groups:
            rep = ingest(self.conn, provider, batch, self.clock,
                         attempts=self.config.data.fetch_attempts, sleep=self.sleep)
            statuses.append(rep.status)
            parts.append(f"{provider.name} {rep.status}: {rep.inserted} inserted, {rep.rejected} rejected "
                         f"({len(batch)} assets)")
        if unrouted:
            statuses.append("partial")
            parts.append(f"no enabled provider for {len(unrouted)} asset(s): {', '.join(unrouted[:5])}")
        overall = ("ok" if statuses and all(x == "ok" for x in statuses)
                   else "failed" if all(x == "failed" for x in statuses) else "partial")
        self._job_quotes(now)
        return f"{overall}: " + "; ".join(parts)

    def _job_quotes(self, now) -> None:
        """Refresh live reference quotes (one metadata call per dex in use); never fatal."""
        try:
            from ..data.quotes import refresh_quotes
            refresh_quotes(self.conn, self.config.providers.enabled, self._providers, now)
        except Exception as exc:  # optional: daily bars remain the research input
            log.warning("quote refresh failed: %s", exc)

    def _job_outcomes(self, now) -> str:
        rep = resolve_due(self.conn, now)
        return (f"{rep.resolved} resolved, {rep.missing} missing, {rep.invalidated} invalidated, "
                f"{rep.expired} expired, {rep.void} void")

    def _job_analysis(self, now) -> str:
        keys = self._watchlist("analysis")
        if not keys:
            return "no assets"
        closed = self.conn.execute("SELECT DISTINCT asset_id FROM sim_positions WHERE status='open'").fetchall() \
            if self._has_table("sim_positions") else []
        rep = analyze(self.conn, keys, now, AnalysisSettings.from_config(self.config),
                      positions={r[0] for r in closed}, kind="scheduled")
        return f"{rep.created} forecasts created, {rep.existing} existing"

    def _job_alerts(self, now) -> str:
        if self.notifier is None:
            return "no notifier configured"
        cfg = self.config.alerts
        out = evaluate_alerts(self.conn, AlertConfig(cfg.enabled, cfg.cooldown_minutes, cfg.quiet_start,
                                                     cfg.quiet_end, cfg.notify_hold), self.notifier, now)
        return ", ".join(f"{k}={v}" for k, v in out.items())

    def _job_discovery(self, now) -> str:
        """Daily Atlas selection. Stored as a proposal; applied to the Atlas group only when
        the owner has switched on auto-management. The personal group is never touched."""
        if "hyperliquid" not in self.config.providers.enabled:
            return "skipped: hyperliquid provider not enabled"
        # The universe excludes the owner's instruments, so discovery waits for them.
        if not self.conn.execute("SELECT 1 FROM personal_allocation WHERE confirmed_at IS NOT NULL"
                                 " AND status IN ('resolved','alias') LIMIT 1").fetchone():
            return "skipped: personal allocation not confirmed yet"
        from ..atlas import selection
        from ..providers import get_provider

        prov = self._providers.setdefault("hyperliquid", get_provider("hyperliquid"))
        out = selection.run_selection(self.conn, prov, now, sleep=self.sleep)
        run = out["run"]
        msg = f"run {run['run_id']}: {run['selected']} selected of {run['eligible']} eligible"
        if selection.auto_manage_enabled(self.conn):
            done = selection.apply_run(self.conn, run["run_id"], now, approve=True,
                                       applied_by="auto-manage (owner setting)",
                                       max_assets=self.config.watchlist.max_assets)
            msg += f"; auto-applied: +{len(done['added'])} -{len(done['removed'])}"
        else:
            msg += "; waiting for owner approval"
        return msg

    def _has_table(self, name: str) -> bool:
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                 (name,)).fetchone() is not None

    # -- loops ---------------------------------------------------------------
    def run_once(self) -> dict:
        return self.tick("once")

    def run_forever(self, max_ticks: int | None = None) -> int:
        ticks = 0
        while not self._stop.is_set():
            try:
                self.tick("start" if ticks == 0 else "tick")
            except KeyboardInterrupt:
                break
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            self.sleep(self.config.service.tick_seconds)
        return ticks


def _json(d: dict) -> str:
    import json

    return json.dumps(d, default=str)
