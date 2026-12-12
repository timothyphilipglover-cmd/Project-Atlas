"""Outcome evaluator: resolve immutable forecasts at their recorded horizon.

Rules: only the bar at the recorded endpoint session counts (never a neighbour);
stale/missing endpoints stay unresolved until a grace period then become
"missing"; triggered invalidation conditions resolve as "invalidated"; abstained
forecasts are recorded as "abstained" so coverage is honest. Outcomes are
inserted once and never updated.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..calendars import calendar_for
from ..clock import parse_utc, utc_iso
from ..db.connection import write_transaction
from ..forecasts.conventions import MISSING_GRACE_SESSIONS, direction_of
from ..forecasts.store import ForecastView


@dataclass
class OutcomeReport:
    resolved: int = 0
    missing: int = 0
    invalidated: int = 0
    abstained: int = 0
    pending: int = 0
    errors: list = field(default_factory=list)

    def to_dict(self):
        return dict(self.__dict__)


def resolve_due(conn: sqlite3.Connection, now: datetime, limit: int = 5000) -> OutcomeReport:
    rows = conn.execute(
        "SELECT f.* FROM forecasts f LEFT JOIN forecast_outcomes o ON o.forecast_id = f.forecast_id"
        " WHERE o.forecast_id IS NULL AND f.evaluation_deadline <= ? ORDER BY f.evaluation_deadline LIMIT ?",
        (utc_iso(now), limit)).fetchall()
    rep = OutcomeReport()
    for r in rows:
        f = ForecastView(r)
        outcome = _evaluate(conn, f, now)
        if outcome is None:
            rep.pending += 1
            continue
        with write_transaction(conn):
            exists = conn.execute("SELECT 1 FROM forecast_outcomes WHERE forecast_id=?",
                                  (f["forecast_id"],)).fetchone()
            if exists:
                continue
            cols = ",".join(outcome)
            conn.execute(f"INSERT INTO forecast_outcomes ({cols}) VALUES ({','.join('?' * len(outcome))})",
                         tuple(outcome.values()))
        getattr(rep, outcome["status"] if outcome["status"] != "resolved" else "resolved")
        setattr(rep, outcome["status"] if outcome["status"] != "resolved" else "resolved",
                getattr(rep, outcome["status"] if outcome["status"] != "resolved" else "resolved") + 1)
    return rep


def _evaluate(conn, f: ForecastView, now: datetime) -> dict | None:
    fid = f["forecast_id"]
    if f["predicted_direction"] == "abstain":
        return {"forecast_id": fid, "status": "abstained", "evaluated_at": utc_iso(now),
                "note": "model abstained; counted in coverage, not accuracy"}
    cal = calendar_for(f["asset_class"], "crypto" if f["asset_class"] == "crypto" else _venue_of(conn, f["asset_id"]))
    provider = f["reference_source"]
    endpoint = date.fromisoformat(f["endpoint_session"])
    ref_session = date.fromisoformat(f["reference_session"])
    bars = conn.execute(
        "SELECT session_date, close FROM observations WHERE asset_id=? AND provider=? AND session_date > ?"
        " AND session_date <= ? ORDER BY session_date", (f["asset_id"], provider, ref_session.isoformat(),
                                                         endpoint.isoformat())).fetchall()
    invalidation = f.json("invalidation_json") or []
    for cond in invalidation:
        kind, level = cond.get("type"), cond.get("level")
        if level is None:
            continue
        for b in bars:
            if (kind == "close_below" and b["close"] < level) or (kind == "close_above" and b["close"] > level):
                return {"forecast_id": fid, "status": "invalidated", "evaluated_at": utc_iso(now),
                        "note": f"{kind} {level} on {b['session_date']}"}
    end_bar = next((b for b in bars if b["session_date"] == endpoint.isoformat()), None)
    if end_bar is None:
        grace_end = cal.add_sessions(endpoint, MISSING_GRACE_SESSIONS)
        if now >= cal.session_close_utc(grace_end):
            return {"forecast_id": fid, "status": "missing", "evaluated_at": utc_iso(now),
                    "note": f"no bar at endpoint session {endpoint} after grace"}
        return None
    ret = end_bar["close"] / f["reference_price"] - 1
    realized = direction_of(ret, f["neutral_band"])
    predicted = f["predicted_direction"]
    correct = None if "neutral" in (realized, predicted) else int(predicted == realized)
    return {
        "forecast_id": fid, "status": "resolved", "endpoint_price": end_bar["close"],
        "realized_return": ret, "realized_direction": realized, "is_correct": correct,
        "evaluated_at": utc_iso(now),
        "note": None if correct is not None else "neutral prediction or outcome; reported separately",
    }


def _venue_of(conn, asset_id: str) -> str:
    row = conn.execute("SELECT venue FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
    return row[0] if row else "XNAS"


@dataclass
class OutcomeSummary:
    by_status: dict = field(default_factory=dict)
    by_direction: dict = field(default_factory=dict)

    def to_dict(self):
        return dict(self.__dict__)


def summarise(conn, model_role: str = "active") -> OutcomeSummary:
    rows = conn.execute(
        "SELECT o.status, f.predicted_direction, o.realized_direction, count(*) n FROM forecast_outcomes o"
        " JOIN forecasts f ON f.forecast_id = o.forecast_id WHERE f.model_role=? GROUP BY 1,2,3",
        (model_role,)).fetchall()
    s = OutcomeSummary()
    for r in rows:
        s.by_status[r["status"]] = s.by_status.get(r["status"], 0) + r["n"]
        key = f"{r['predicted_direction']}->{r['realized_direction'] or '-'}"
        s.by_direction[key] = s.by_direction.get(key, 0) + r["n"]
    return s


def stale_unresolved(conn, now: datetime) -> int:
    return conn.execute("SELECT count(*) FROM forecasts f LEFT JOIN forecast_outcomes o ON o.forecast_id="
                        "f.forecast_id WHERE o.forecast_id IS NULL AND f.evaluation_deadline < ?",
                        (utc_iso(now - timedelta(days=30)),)).fetchone()[0]
