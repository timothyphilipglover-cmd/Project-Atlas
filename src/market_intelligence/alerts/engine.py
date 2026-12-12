"""macOS notifications and the alert evaluation engine.

Every notification is labelled research/simulation only. Alerts are opt-in and
only fire for validated strong research states or invalidations; NO_ACTION never
alerts and HOLD is dashboard-only by default. Delivery is deduplicated by a
stable event id, with cooldowns and quiet hours, and permission failures are
recorded rather than crashing the service.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, time as dtime

from ..clock import utc_iso
from ..forecasts.store import latest_forecasts

DISCLAIMER = "Research / simulation only. Not advice; no real-money execution."
ALERTABLE = {"STRONG_BUY", "STRONG_SELL"}


class NotificationPermission(RuntimeError):
    """The operating system refused to display the notification."""


@dataclass
class MacNotifier:
    """Wraps `osascript display notification`; injectable runner for tests."""

    runner: callable = None

    def __post_init__(self):
        if self.runner is None:
            self.runner = self._osascript

    # Fixed script; title and body arrive as argv, so alert text (which may contain
    # untrusted asset names or notes) is never parsed as AppleScript source.
    SCRIPT = ("on run argv", 'display notification (item 2 of argv) with title (item 1 of argv)'
              ' sound name "Glass"', "end run")

    @staticmethod
    def command(title: str, body: str) -> list[str]:
        cmd = ["osascript"]
        for line in MacNotifier.SCRIPT:
            cmd += ["-e", line]
        return cmd + [str(title), str(body)]

    @staticmethod
    def _osascript(title: str, body: str) -> int:
        proc = subprocess.run(MacNotifier.command(title, body), capture_output=True, text=True, timeout=10)
        return proc.returncode

    def send(self, title: str, body: str) -> None:
        try:
            code = self.runner(title, body)
        except (OSError, subprocess.SubprocessError) as exc:
            raise NotificationPermission(f"cannot show notification: {exc}") from None
        if code not in (0, None):
            raise NotificationPermission(f"osascript exited {code}; notifications may be denied "
                                         "in System Settings")


@dataclass
class AlertConfig:
    enabled: bool
    cooldown_minutes: int = 240
    quiet_start: str = "22:00"
    quiet_end: str = "07:00"
    notify_hold: bool = False


def in_quiet_hours(now: datetime, start: str, end: str) -> bool:
    t = now.astimezone().time()
    s = dtime.fromisoformat(start)
    e = dtime.fromisoformat(end)
    return (s <= t or t < e) if s > e else (s <= t < e)


def event_id(asset_id: str, horizon: int, state: str, forecast_id: str) -> str:
    return "al_" + hashlib.sha256(f"{asset_id}|{horizon}|{state}|{forecast_id}".encode()).hexdigest()[:20]


def _payload(f, freshness=None) -> dict:
    return {
        "asset_id": f["asset_id"], "horizon": f["horizon"], "state": f["research_state"],
        "direction": f["predicted_direction"], "probability_up": f["probability_up"],
        "probability_status": f["probability_status"], "evidence": f.json("evidence_json"),
        "counter_evidence": f.json("counter_evidence_json"),
        "invalidation": f.json("invalidation_json"), "data_quality": f.json("data_quality_json"),
        "is_synthetic": bool(f["is_synthetic"]), "disclaimer": DISCLAIMER,
    }


def _body(p: dict) -> str:
    synth = " [SYNTHETIC DATA]" if p["is_synthetic"] else ""
    ev = (p["evidence"] or ["no supporting evidence recorded"])[0]
    ce = (p["counter_evidence"] or ["none recorded"])[0]
    prob = (f"p(up) {p['probability_up']:.2f} ({p['probability_status']})"
            if p["probability_up"] is not None else f"probability {p['probability_status']}")
    return (f"{p['asset_id']} h{p['horizon']} · {p['state']} · {prob}{synth}\n"
            f"+ {ev}\n- {ce}\n{DISCLAIMER}")


def alert_counts(conn: sqlite3.Connection) -> dict:
    total, delivered = conn.execute("SELECT count(*), coalesce(sum(delivered), 0) FROM alerts").fetchone()
    return {"total": total, "delivered": delivered}


def send_test(conn: sqlite3.Connection, notifier, now: datetime) -> dict:
    eid = "test_" + hashlib.sha256(utc_iso(now).encode()).hexdigest()[:16]
    body = "TEST notification — Research / simulation only. Not advice."
    delivered, error = 0, None
    try:
        notifier.send("Market Intelligence — TEST", body)
        delivered = 1
    except NotificationPermission as exc:
        error = str(exc)
    conn.execute(
        "INSERT INTO alerts (event_id, kind, asset_id, state, created_at, delivered, error,"
        " payload_json, is_test) VALUES (?,?,?,?,?,?,?,?,1)",
        (eid, "test", "-", "TEST", utc_iso(now), delivered, error, json.dumps({"body": body})))
    return {"event_id": eid, "delivered": bool(delivered), "error": error}


def evaluate(conn: sqlite3.Connection, cfg: AlertConfig, notifier, now: datetime) -> dict:
    """Returns counts; never raises for delivery problems."""
    out = {"evaluated": 0, "queued": 0, "suppressed": 0, "invalidations": 0, "disabled": 0,
           "permission_errors": 0}
    if not cfg.enabled:
        out["disabled"] = 1
        return out
    quiet = in_quiet_hours(now, cfg.quiet_start, cfg.quiet_end)
    for f in latest_forecasts(conn, role="active", limit=500):
        state = f["research_state"]
        if state == "NO_ACTION" or (state == "HOLD" and not cfg.notify_hold):
            continue
        if state not in ALERTABLE and not (state == "HOLD" and cfg.notify_hold):
            continue
        out["evaluated"] += 1
        eid = event_id(f["asset_id"], f["horizon"], state, f["forecast_id"])
        if conn.execute("SELECT 1 FROM alerts WHERE event_id=?", (eid,)).fetchone():
            out["suppressed"] += 1
            continue
        prev = conn.execute("SELECT state, updated_at FROM alert_state WHERE asset_id=? AND horizon=?",
                            (f["asset_id"], f["horizon"])).fetchone()
        last = conn.execute("SELECT created_at FROM alerts WHERE asset_id=? AND horizon=? AND kind='state'"
                            " ORDER BY id DESC LIMIT 1", (f["asset_id"], f["horizon"])).fetchone()
        if last and prev and prev["state"] == state:
            age = (now - datetime.fromisoformat(last["created_at"])).total_seconds() / 60
            if age < cfg.cooldown_minutes:
                out["suppressed"] += 1
                continue  # same state inside cooldown: dedupe, no row
        payload = _payload(f)
        delivered, suppressed, error = 0, None, None
        if quiet:
            suppressed = "quiet_hours"
            out["suppressed"] += 1
        else:
            try:
                notifier.send(f"Market Intelligence — {state}", _body(payload))
                delivered = 1
            except NotificationPermission as exc:
                suppressed, error = "permission", str(exc)
                out["permission_errors"] += 1
        conn.execute(
            "INSERT INTO alerts (event_id, kind, asset_id, horizon, state, forecast_id, created_at,"
            " delivered, suppressed, error, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (eid, "state", f["asset_id"], f["horizon"], state, f["forecast_id"], utc_iso(now),
             delivered, suppressed, error, json.dumps(payload)))
        conn.execute(
            "INSERT INTO alert_state (asset_id, horizon, state, forecast_id, updated_at) VALUES (?,?,?,?,?)"
            " ON CONFLICT (asset_id, horizon) DO UPDATE SET state=excluded.state,"
            " forecast_id=excluded.forecast_id, updated_at=excluded.updated_at",
            (f["asset_id"], f["horizon"], state, f["forecast_id"], utc_iso(now)))
        out["queued"] += 1
    for row in conn.execute("SELECT i.forecast_id, f.asset_id, f.horizon, i.condition, i.invalidated_at"
                            " FROM forecast_invalidations i JOIN forecasts f"
                            " ON f.forecast_id=i.forecast_id"):
        eid = "inv_" + hashlib.sha256(f"{row['forecast_id']}|invalidated".encode()).hexdigest()[:20]
        if conn.execute("SELECT 1 FROM alerts WHERE event_id=?", (eid,)).fetchone():
            continue
        out["invalidations"] += 1
        delivered, suppressed, error = 0, None, None
        body = (f"{row['asset_id']} h{row['horizon']} forecast invalidated: {row['condition']}\n"
                f"Original forecast kept unchanged. {DISCLAIMER}")
        if quiet:
            suppressed = "quiet_hours"
        else:
            try:
                notifier.send("Market Intelligence — INVALIDATED", body)
                delivered = 1
            except NotificationPermission as exc:
                suppressed, error = "permission", str(exc)
                out["permission_errors"] += 1
        conn.execute(
            "INSERT OR IGNORE INTO alerts (event_id, kind, asset_id, horizon, state, forecast_id,"
            " created_at, delivered, suppressed, error, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (eid, "invalidation", row["asset_id"], row["horizon"], "INVALIDATED", row["forecast_id"],
             utc_iso(now), delivered, suppressed, error, json.dumps({"condition": row["condition"],
                                                                      "disclaimer": DISCLAIMER})))
    return out
