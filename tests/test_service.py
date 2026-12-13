import json
from datetime import datetime, timedelta, timezone

import pytest

from market_intelligence.alerts.engine import (AlertConfig, NotificationPermission, evaluate,
                                               in_quiet_hours, permission_status, send_test,
                                               set_alerts_enabled, set_muted)
from market_intelligence.clock import FixedClock
from market_intelligence.config import Config
from market_intelligence.data.ingest import ingest
from market_intelligence.errors import ApprovalRequired
from market_intelligence.forecasts.store import insert_forecast
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetSpec
from market_intelligence.service import health, launchagent
from market_intelligence.service.health import AlreadyRunning, ServiceLock
from market_intelligence.service.scheduler import Service

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")


class Clock:
    """Advanceable clock for scheduler tests."""

    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at

    def advance(self, **kw):
        self.at = self.at + timedelta(**kw)


class FakeNotifier:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send(self, title, body):
        if self.fail:
            raise NotificationPermission("denied in System Settings")
        self.sent.append((title, body))


@pytest.fixture
def seeded(repo, conn):
    # Demo asset: synthetic fixture data is only ever routed to source='fixture' assets.
    repo.add(AssetSpec("stock", "XNAS", "AAPL", "USD", source="fixture"), approve=True)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW))
    return conn


def service(conn, clock, notifier=None, config=None, reduce=lambda c: (False, "")):
    return Service(conn, config or Config.defaults(), clock, notifier=notifier or FakeNotifier(),
                   sleep=lambda s: None, reduce_check=reduce)


def strong_forecast(conn, state="STRONG_BUY", forecast_id=None, horizon=2, as_of="2025-06-30T23:00:00+00:00",
                    deadline="2025-07-08T20:00:00+00:00", prob_status="calibrated", synthetic=False,
                    decision_state=None):
    f = conn.execute("SELECT * FROM observations WHERE asset_id=? ORDER BY session_date DESC LIMIT 1",
                     (AAPL.asset_id,)).fetchone()
    rec = {
        "asset_id": AAPL.asset_id, "asset_class": "stock", "horizon": horizon, "horizon_unit": "session",
        "created_at": as_of, "as_of": as_of, "reference_obs_id": f["id"],
        "reference_session": f["session_date"], "reference_price": f["close"], "reference_source": "fixture",
        "endpoint_session": "2025-07-05", "evaluation_deadline": deadline,
        "convention_version": "conv-v1", "neutral_band": 0.0, "model_id": "test", "model_version": "1",
        "model_role": "active", "feature_version": "f", "predicted_direction": "up",
        "probability_up": 0.7 if prob_status == "calibrated" else None, "probability_status": prob_status,
        "research_state": state, "decision_state": decision_state or state,
        "state_reason": "validated gate", "features_json": {}, "evidence_json": ["trend +"],
        "counter_evidence_json": [], "regime_json": {},
        "data_quality_json": {"freshness": "current", "data_status": "historical"},
        "invalidation_json": [], "provenance_json": {"synthetic": synthetic},
        "is_synthetic": int(synthetic),
    }
    if forecast_id:
        rec["forecast_id"] = forecast_id
    from market_intelligence.forecasts.store import forecast_id as make_id

    rec.setdefault("forecast_id", make_id(AAPL.asset_id, horizon, as_of, "test", "1"))
    if state == "STRONG_SELL":
        rec["strong_sell_kind"] = "bearish_view"
        rec["predicted_direction"] = "down"
        rec["probability_up"] = 0.3 if prob_status == "calibrated" else None
    insert_forecast(conn, rec)
    return rec["forecast_id"]


# --- lock and scheduling -------------------------------------------------------

def test_single_instance_lock(tmp_path):
    a = ServiceLock(tmp_path / "s.lock").acquire()
    with pytest.raises(AlreadyRunning):
        ServiceLock(tmp_path / "s.lock").acquire()
    a.release()
    b = ServiceLock(tmp_path / "s.lock").acquire()
    b.release()


def test_tick_runs_jobs_and_persists_state(seeded):
    clock = Clock(NOW)
    svc = service(seeded, clock)
    out = svc.run_once()
    assert out["status"] == "ok"
    assert set(out["actions"]) == {"ingest", "outcomes", "analysis", "alerts", "discovery"}
    # No confirmed personal allocation yet: discovery waits (and stays offline).
    assert out["actions"]["discovery"] == "skipped: personal allocation not confirmed yet"
    state = {r[0]: r[1] for r in seeded.execute("SELECT key, value FROM service_state")}
    assert state["last_ingest"] and state["last_analysis"]
    run = seeded.execute("SELECT status, actions_json FROM service_runs").fetchone()
    assert run["status"] == "ok" and "ingest" in json.loads(run["actions_json"])


def test_intervals_respected_and_missed_ticks_collapse(seeded):
    clock = Clock(NOW)
    svc = service(seeded, clock)
    svc.run_once()
    clock.advance(minutes=1)
    second = svc.run_once()
    assert second["actions"] == {}  # nothing due one minute later
    clock.advance(days=3)  # slept / offline: one catch-up run, no backlog
    third = svc.run_once()
    assert set(third["actions"]) >= {"ingest", "analysis"}
    clock.advance(seconds=10)
    assert svc.run_once()["actions"] == {}


def test_pause_blocks_jobs(seeded):
    svc = service(seeded, Clock(NOW))
    svc.pause()
    assert svc.run_once() == {"status": "paused"}
    svc.resume()
    assert svc.run_once()["status"] == "ok"


def test_failure_backoff_then_recovery(seeded, monkeypatch):
    import market_intelligence.service.scheduler as sched

    clock = Clock(NOW)
    svc = service(seeded, clock)
    real_ingest = sched.ingest

    def boom(*a, **k):
        raise ConnectionError("network down")

    monkeypatch.setattr(sched, "ingest", boom)
    out = svc.run_once()
    assert out["actions"]["ingest"].startswith("error: ConnectionError")
    assert seeded.execute("SELECT value FROM service_state WHERE key='failures_ingest'").fetchone()[0] == "1"
    # within backoff window: ingest not attempted again
    clock.advance(minutes=5)
    assert "ingest" not in svc.run_once()["actions"]
    # after backoff (15 * 2^1 = 30 min): retried, then recovers
    monkeypatch.setattr(sched, "ingest", real_ingest)
    clock.advance(minutes=30)
    out = svc.run_once()
    assert out["actions"]["ingest"].startswith("ok")
    assert seeded.execute("SELECT value FROM service_state WHERE key='failures_ingest'").fetchone()[0] == "0"


def test_interrupted_tick_is_recorded(seeded, monkeypatch):
    import market_intelligence.service.scheduler as sched

    svc = service(seeded, Clock(NOW))

    def interrupt(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(sched, "ingest", interrupt)
    with pytest.raises(KeyboardInterrupt):
        svc.run_once()
    row = seeded.execute("SELECT status, finished_at FROM service_runs").fetchone()
    assert row["status"] == "interrupted" and row["finished_at"]


def test_reduced_workload_skips_analysis(seeded):
    svc = service(seeded, Clock(NOW), reduce=lambda c: (True, "battery 12%"))
    out = svc.run_once()
    assert "skipped: reduced workload" in out["actions"]["analysis"]
    assert out["reduced"] is True


def test_watchlist_work_is_bounded(seeded):
    cfg = Config.defaults()
    svc = Service(seeded, cfg, Clock(NOW), notifier=FakeNotifier(), sleep=lambda s: None,
                  reduce_check=lambda c: (False, ""))
    assert len(svc._watchlist()) <= cfg.service.assets_per_tick


# --- alerts -------------------------------------------------------------------

def test_alerts_disabled_by_default(seeded):
    notifier = FakeNotifier()
    out = evaluate(seeded, AlertConfig(enabled=False), notifier, NOW)
    assert out["disabled"] == 1 and notifier.sent == []
    assert seeded.execute("SELECT count(*) FROM alerts").fetchone()[0] == 0


def test_strong_state_alerts_once_and_deduplicates(seeded):
    strong_forecast(seeded)
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01")
    out = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert out["queued"] == 1 and len(notifier.sent) == 1
    title, body = notifier.sent[0]
    # User-facing state is BUY (STRONG_BUY is the internal classification).
    assert title == "Atlas — BUY AAPL" and "STRONG" not in title
    assert "Research / simulation only" in body and "SYNTHETIC" not in body
    assert "p(up) 0.70 calibrated" in body and "ref " in body and "2 sessions" in body
    again = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert again["queued"] == 0 and again["suppressed"] >= 1


def test_cooldown_suppresses_repeats(seeded):
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, cooldown_minutes=240, quiet_start="00:00", quiet_end="00:01")
    t = NOW.replace(hour=12)
    strong_forecast(seeded, horizon=3, as_of=(t - timedelta(minutes=10)).isoformat())
    assert evaluate(seeded, cfg, notifier, t)["queued"] == 1
    # Same state, newer forecast, inside the cooldown: deduplicated, no new row.
    strong_forecast(seeded, horizon=3, as_of=(t + timedelta(minutes=5)).isoformat())
    out = evaluate(seeded, cfg, notifier, t + timedelta(minutes=5))
    assert out["queued"] == 0 and out["suppressed"] >= 1
    assert seeded.execute("SELECT count(*) FROM alerts").fetchone()[0] == 1
    # After the cooldown, a still-strong state may alert again.
    out2 = evaluate(seeded, cfg, notifier, t + timedelta(minutes=241))
    assert out2["queued"] == 1


def test_no_action_and_hold_never_alert(seeded):
    strong_forecast(seeded, state="NO_ACTION")
    strong_forecast(seeded, state="HOLD", horizon=3)
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, notify_hold=False, quiet_start="00:00", quiet_end="00:01")
    out = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert out["queued"] == 0 and notifier.sent == []


def test_synthetic_forecasts_never_alert(seeded):
    strong_forecast(seeded, synthetic=True)
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01")
    out = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert out["queued"] == 0 and out["invalid_data"] == 1 and notifier.sent == []


def test_legacy_strong_forecasts_never_alert(seeded):
    fid = strong_forecast(seeded, decision_state="LEGACY")
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01")
    out = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert out["queued"] == 0 and out["invalid_data"] == 1 and notifier.sent == []
    assert seeded.execute("SELECT decision_state FROM forecasts WHERE forecast_id=?", (fid,)).fetchone()[0] == "LEGACY"


def test_quiet_hours_suppress_delivery(seeded):
    now = datetime.now(timezone.utc)
    strong_forecast(seeded, deadline=(now + timedelta(days=3)).isoformat())
    notifier = FakeNotifier()
    local = now.astimezone()
    start = local.strftime("%H:%M")
    end = ((local + timedelta(hours=2)).strftime("%H:%M"))
    cfg = AlertConfig(enabled=True, quiet_start=start, quiet_end=end)
    out = evaluate(seeded, cfg, notifier, now)
    assert out["queued"] == 1 and notifier.sent == []  # recorded, not delivered
    row = seeded.execute("SELECT delivered, suppressed FROM alerts").fetchone()
    assert row["delivered"] == 0 and row["suppressed"] == "quiet_hours"


def test_permission_denial_is_recorded_not_fatal(seeded):
    strong_forecast(seeded)
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01")
    out = evaluate(seeded, cfg, FakeNotifier(fail=True), NOW.replace(hour=12))
    assert out["permission_errors"] == 1 and out["queued"] == 1
    row = seeded.execute("SELECT delivered, suppressed, error FROM alerts").fetchone()
    assert row["delivered"] == 0 and row["suppressed"] == "permission" and "denied" in row["error"]


def test_invalidations_alert_without_touching_forecasts(seeded):
    fid = strong_forecast(seeded)
    seeded.execute("INSERT INTO forecast_invalidations (forecast_id, invalidated_at, condition, detail)"
                   " VALUES (?, '2025-06-30T00:00:00+00:00', 'close_below', 'support broken')", (fid,))
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01")
    out = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert out["invalidations"] == 1
    # Recorded for the notification centre; system notifications are for BUY/SELL only.
    assert not any("INVALIDATED" in t for t, _ in notifier.sent)
    row = seeded.execute("SELECT delivered, suppressed FROM alerts WHERE kind='invalidation'").fetchone()
    assert tuple(row) == (0, "dashboard_only")
    assert seeded.execute("SELECT research_state FROM forecasts WHERE forecast_id=?", (fid,)).fetchone()[0] == "STRONG_BUY"
    assert evaluate(seeded, cfg, notifier, NOW.replace(hour=12))["invalidations"] == 0


def test_runtime_switch_overrides_config_and_mutes_are_per_asset(seeded):
    strong_forecast(seeded)
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=False, quiet_start="00:00", quiet_end="00:01")
    set_alerts_enabled(seeded, True, NOW)
    set_muted(seeded, AAPL.asset_id, True, NOW)
    out = evaluate(seeded, cfg, notifier, NOW.replace(hour=12))
    assert out["muted"] == 1 and notifier.sent == []
    set_muted(seeded, AAPL.asset_id, False, NOW)
    assert evaluate(seeded, cfg, notifier, NOW.replace(hour=12))["queued"] == 1
    set_alerts_enabled(seeded, False, NOW)
    assert evaluate(seeded, AlertConfig(enabled=True), notifier, NOW.replace(hour=12))["disabled"] == 1


def test_stale_or_expired_forecasts_never_alert(seeded):
    fid = strong_forecast(seeded)
    notifier = FakeNotifier()
    cfg = AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01")
    # Past the evaluation deadline (2025-07-08T20:00Z): expired, no alert.
    out = evaluate(seeded, cfg, notifier, datetime(2025, 7, 9, 12, tzinfo=timezone.utc))
    assert out["stale"] == 1 and notifier.sent == [] and fid


def test_uncalibrated_probability_is_not_shown(seeded):
    strong_forecast(seeded, prob_status="not_calibrated")
    notifier = FakeNotifier()
    evaluate(seeded, AlertConfig(enabled=True, quiet_start="00:00", quiet_end="00:01"), notifier,
             NOW.replace(hour=12))
    body = notifier.sent[0][1]
    assert "NOT CALIBRATED" in body and "p(up)" not in body


def test_permission_status_reports_last_attempt(seeded):
    assert permission_status(seeded)["status"] == "unknown"
    send_test(seeded, FakeNotifier(fail=True), NOW)
    assert permission_status(seeded)["status"] == "denied"
    send_test(seeded, FakeNotifier(), NOW + timedelta(minutes=1))
    assert permission_status(seeded)["status"] == "allowed"


def test_test_notification_is_labelled(seeded):
    notifier = FakeNotifier()
    out = send_test(seeded, notifier, NOW)
    assert out["delivered"] and "TEST" in notifier.sent[0][0]
    assert "Research / simulation only" in notifier.sent[0][1]
    assert seeded.execute("SELECT is_test FROM alerts").fetchone()[0] == 1


def test_quiet_hours_helper():
    at = lambda h: datetime(2025, 1, 1, h, 30, tzinfo=datetime.now().astimezone().tzinfo)  # noqa: E731
    assert in_quiet_hours(at(23), "22:00", "07:00")
    assert in_quiet_hours(at(3), "22:00", "07:00")
    assert not in_quiet_hours(at(12), "22:00", "07:00")
    assert in_quiet_hours(at(13), "13:00", "14:00")


# --- health and LaunchAgent ----------------------------------------------------

def test_health_snapshot(seeded, tmp_path):
    snap = health.snapshot(seeded, tmp_path, Config.defaults())
    for key in ("last_tick", "paused", "running", "launchagent", "providers", "queues", "counts",
                "resources", "alerts_enabled"):
        assert key in snap
    assert snap["running"] is False
    assert snap["counts"]["assets_active"] == 1
    assert "rss_mb" in snap["resources"]
    lock = ServiceLock(tmp_path / "service.lock").acquire()
    try:
        assert health.snapshot(seeded, tmp_path, Config.defaults())["running"] is True
    finally:
        lock.release()


def test_reduce_workload_rules():
    cfg = Config.defaults().service
    low = lambda: {"percent": 12, "on_battery": True, "charging": False}  # noqa: E731
    full = lambda: {"percent": 80, "on_battery": False, "charging": True}  # noqa: E731
    assert health.should_reduce(cfg, battery=low, pressure=lambda: "normal")[0] is True
    assert health.should_reduce(cfg, battery=full, pressure=lambda: "critical")[0] is True
    assert health.should_reduce(cfg, battery=full, pressure=lambda: "normal")[0] is False


def test_launchagent_requires_approval_and_writes_plist(tmp_path):
    plist = tmp_path / "agent.plist"
    with pytest.raises(ApprovalRequired):
        launchagent.install("/usr/bin/python3", tmp_path, tmp_path, None, approve=False, path=plist)
    out = launchagent.install("/usr/bin/python3", tmp_path, tmp_path, None, approve=True,
                              path=plist, run_launchctl=False)
    assert out["installed"] and plist.exists()
    data = launchagent.plistlib.loads(plist.read_bytes())
    assert data["Label"] == launchagent.LABEL
    assert data["ProgramArguments"][-2:] == ["service", "run"]
    assert data["RunAtLoad"] is True and "LimitLoadToSessionType" not in data
    assert str(tmp_path) in data["ProgramArguments"]
    assert launchagent.status(plist)["installed"] is True
    assert launchagent.uninstall(path=plist, run_launchctl=False)["removed"] is True
    assert not plist.exists()


# --- CLI smoke ----------------------------------------------------------------

def test_cli_service_once_and_status(tmp_path, capsys):
    from market_intelligence.cli import main

    d = str(tmp_path / "svc")
    args = ["--data-dir", d, "--as-of", "2025-06-30T23:00:00Z"]
    assert main(args + ["fixtures", "load", "--approve"]) == 0
    assert main(args + ["service", "once"]) == 0
    out = capsys.readouterr().out
    assert '"status": "ok"' in out or "ok" in out
    assert main(["--data-dir", d, "service", "status"]) == 0
    assert "paused=False" in capsys.readouterr().out
    assert main(["--data-dir", d, "service", "pause"]) == 0
    assert main(args + ["service", "once"]) == 0
    assert "paused" in capsys.readouterr().out


def test_watchlist_batches_rotate_over_every_asset(repo, conn):
    """With more assets than assets_per_tick, successive ticks cover all of them."""
    from market_intelligence.registry import AssetSpec as Spec

    repo.add_many([Spec("crypto", "COINBASE", f"RR{i:02d}", "USD") for i in range(23)], approve=True)
    ids = sorted(r[0] for r in conn.execute("SELECT asset_id FROM assets WHERE status='active'"))
    svc = service(conn, Clock(NOW))
    batches = []
    for _ in range(3):
        batch = [k.asset_id for k in svc._watchlist("ingest")]
        assert len(batch) == 10  # bounded work every tick
        batches.append(batch)
    assert len(set().union(*map(set, batches))) == 23  # third batch wrapped to fill up
    assert batches[1][0] == ids[10] and batches[2][0] == ids[20]
    # cursor persists across a restart (new Service instance continues where it left off)
    assert service(conn, Clock(NOW))._watchlist("ingest")[0].asset_id == ids[7]
    # jobs keep independent cursors: analysis has not run yet
    assert svc._watchlist("analysis")[0].asset_id == ids[0]
