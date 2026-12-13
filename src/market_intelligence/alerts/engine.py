"""macOS notifications and the alert evaluation engine.

Every notification is labelled research/simulation only. Alerts are opt-in and only
fire for validated BUY/SELL research states (internally STRONG_BUY / STRONG_SELL, which
the decision engine emits only through a validated gate). NO_ACTION never alerts, HOLD
is dashboard-only by default, and forecast invalidations go to the in-app notification
centre without a system notification. Delivery is deduplicated by a stable event id,
with cooldowns, quiet hours, a global on/off switch and per-asset mutes; forecasts on
stale data or past their evaluation deadline never alert; permission failures are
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
# User-facing names: STRONG BUY/SELL are the internal, higher-confidence classifications.
DISPLAY_STATE = {"STRONG_BUY": "BUY", "STRONG_SELL": "SELL", "HOLD": "HOLD", "NO_ACTION": "NO ACTION"}
APP_TITLE = "Atlas"
STALE_FRESHNESS = ("stale", "unavailable")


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


def display_state(state: str) -> str:
    return DISPLAY_STATE.get(state, state)


def alerts_enabled(conn: sqlite3.Connection, cfg: "AlertConfig") -> bool:
    """The owner's runtime switch (Settings / `alerts on|off`) overrides the config default."""
    row = conn.execute("SELECT value FROM app_settings WHERE key='alerts_enabled'").fetchone()
    return (row[0] == "on") if row else bool(cfg.enabled)


def set_alerts_enabled(conn: sqlite3.Connection, on: bool, now: datetime) -> None:
    conn.execute("INSERT INTO app_settings (key, value, updated_at) VALUES ('alerts_enabled', ?, ?)"
                 " ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 ("on" if on else "off", utc_iso(now)))


def muted_assets(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT asset_id FROM alert_asset_settings WHERE muted=1")}


def set_muted(conn: sqlite3.Connection, asset_id: str, muted: bool, now: datetime) -> None:
    conn.execute("INSERT INTO alert_asset_settings (asset_id, muted, updated_at) VALUES (?,?,?)"
                 " ON CONFLICT (asset_id) DO UPDATE SET muted=excluded.muted, updated_at=excluded.updated_at",
                 (asset_id, 1 if muted else 0, utc_iso(now)))


def permission_status(conn: sqlite3.Connection) -> dict:
    """What the last delivery attempt says about macOS notification permission."""
    row = conn.execute("SELECT created_at, delivered, suppressed, error FROM alerts WHERE delivered=1"
                       " OR suppressed='permission' ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return {"status": "unknown", "detail": "no notification has been attempted yet; send a test"}
    if row["delivered"]:
        return {"status": "allowed", "detail": f"last delivered {row['created_at']}"}
    return {"status": "denied", "detail": f"{row['error']} (at {row['created_at']}); allow notifications "
                                          "for Script Editor / Atlas in System Settings › Notifications"}


def _payload(f, freshness=None) -> dict:
    return {
        "asset_id": f["asset_id"], "horizon": f["horizon"], "state": f["research_state"],
        "display_state": display_state(f["research_state"]), "horizon_unit": f["horizon_unit"],
        "reference_price": f["reference_price"], "reference_source": f["reference_source"],
        "as_of": f["as_of"], "state_reason": f["state_reason"],
        "direction": f["predicted_direction"], "probability_up": f["probability_up"],
        "probability_status": f["probability_status"], "evidence": f.json("evidence_json"),
        "counter_evidence": f.json("counter_evidence_json"),
        "invalidation": f.json("invalidation_json"), "data_quality": f.json("data_quality_json"),
        "is_synthetic": bool(f["is_synthetic"]), "disclaimer": DISCLAIMER,
    }


def _symbol(asset_id: str) -> str:
    parts = asset_id.split(":")
    return parts[2] if len(parts) == 4 else asset_id


def _title(p: dict) -> str:
    return f"{APP_TITLE} — {p['display_state']} {_symbol(p['asset_id'])}"


def _body(p: dict) -> str:
    synth = " [SYNTHETIC DATA]" if p["is_synthetic"] else ""
    ev = (p["evidence"] or ["no supporting evidence recorded"])[0]
    ce = (p["counter_evidence"] or ["none recorded"])[0]
    # A probability is shown only when it is calibrated; otherwise say so.
    prob = (f"p(up) {p['probability_up']:.2f} calibrated"
            if p["probability_up"] is not None and p["probability_status"] == "calibrated" else "NOT CALIBRATED")
    unit = "session" if p.get("horizon_unit") == "session" else "day"
    price = (f" · ref {p['reference_price']:,.4g} ({p.get('reference_source') or 'source n/a'})"
             if p.get("reference_price") is not None else "")
    fresh = (p.get("data_quality") or {}).get("freshness", "unknown")
    return (f"{p['asset_id']} · {p['display_state']} · {p['horizon']} {unit}{'s' if p['horizon'] != 1 else ''}"
            f"{price} · {prob}{synth}\n"
            f"Why: {p.get('state_reason') or ev}\n+ {ev}\n- {ce}\n"
            f"As of {p.get('as_of')} · data {fresh}\n{DISCLAIMER}")


def notification_feed(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """The in-app notification centre: every recorded alert, test and invalidation."""
    seen = _seen_id(conn)
    out = []
    for r in conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)):
        d = dict(r)
        try:
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
        except ValueError:
            d["payload"] = {}
        d["display_state"] = display_state(d["state"])
        d["unread"] = d["id"] > seen
        out.append(d)
    return out


def _seen_id(conn) -> int:
    row = conn.execute("SELECT value FROM app_settings WHERE key='notifications_seen_id'").fetchone()
    try:
        return int(row[0]) if row else 0
    except ValueError:
        return 0


def unread_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT count(*) FROM alerts WHERE id > ? AND is_test = 0", (_seen_id(conn),)).fetchone()[0]


def mark_all_read(conn: sqlite3.Connection, now: datetime) -> None:
    top = conn.execute("SELECT coalesce(max(id), 0) FROM alerts").fetchone()[0]
    conn.execute("INSERT INTO app_settings (key, value, updated_at) VALUES ('notifications_seen_id', ?, ?)"
                 " ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 (str(top), utc_iso(now)))


def alert_counts(conn: sqlite3.Connection) -> dict:
    total, delivered = conn.execute("SELECT count(*), coalesce(sum(delivered), 0) FROM alerts").fetchone()
    return {"total": total, "delivered": delivered}


def send_test(conn: sqlite3.Connection, notifier, now: datetime) -> dict:
    eid = "test_" + hashlib.sha256(f"{utc_iso(now)}|{now.timestamp()}".encode()).hexdigest()[:16]
    body = "TEST notification — Research / simulation only. Not advice."
    delivered, error, suppressed = 0, None, None
    try:
        notifier.send(f"{APP_TITLE} — TEST", body)
        delivered = 1
    except NotificationPermission as exc:
        error, suppressed = str(exc), "permission"
    conn.execute(
        "INSERT OR IGNORE INTO alerts (event_id, kind, asset_id, state, created_at, delivered, suppressed, error,"
        " payload_json, is_test) VALUES (?,?,?,?,?,?,?,?,?,1)",
        (eid, "test", "-", "TEST", utc_iso(now), delivered, suppressed, error, json.dumps({"body": body})))
    return {"event_id": eid, "delivered": bool(delivered), "error": error}


def evaluate(conn: sqlite3.Connection, cfg: AlertConfig, notifier, now: datetime) -> dict:
    """Returns counts; never raises for delivery problems."""
    out = {"evaluated": 0, "queued": 0, "suppressed": 0, "invalidations": 0, "disabled": 0,
           "permission_errors": 0, "muted": 0, "stale": 0, "invalid_data": 0}
    if not alerts_enabled(conn, cfg):
        out["disabled"] = 1
        return out
    quiet = in_quiet_hours(now, cfg.quiet_start, cfg.quiet_end)
    muted = muted_assets(conn)
    for f in latest_forecasts(conn, role="active", limit=500):
        decision = f["decision_state"] if "decision_state" in f.keys() else "LEGACY"
        if decision == "LEGACY":
            out["invalid_data"] += 1
            continue
        state = decision
        if state == "NO_ACTION" or (state == "HOLD" and not cfg.notify_hold):
            continue
        if state not in ALERTABLE and not (state == "HOLD" and cfg.notify_hold):
            continue
        provenance = f.json("provenance_json") or {}
        if (state == "INSUFFICIENT_DATA" or f["is_synthetic"] or provenance.get("synthetic", False)):
            out["invalid_data"] += 1
            continue
        if f["asset_id"] in muted:
            out["muted"] += 1
            continue
        quality = f.json("data_quality_json") or {}
        deadline = f["evaluation_deadline"]
        if (quality.get("freshness") in STALE_FRESHNESS
                or (deadline and datetime.fromisoformat(deadline) <= now)):
            out["stale"] += 1
            continue  # never alert from stale data or an expired forecast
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
                notifier.send(_title(payload), _body(payload))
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
        # Notification centre only: system notifications are for validated BUY/SELL.
        delivered, suppressed, error = 0, "dashboard_only", None
        conn.execute(
            "INSERT OR IGNORE INTO alerts (event_id, kind, asset_id, horizon, state, forecast_id,"
            " created_at, delivered, suppressed, error, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (eid, "invalidation", row["asset_id"], row["horizon"], "INVALIDATED", row["forecast_id"],
             utc_iso(now), delivered, suppressed, error, json.dumps({"condition": row["condition"],
                                                                      "disclaimer": DISCLAIMER})))
    return out
