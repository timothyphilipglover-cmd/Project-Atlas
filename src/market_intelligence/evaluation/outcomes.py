"""Outcome evaluator: resolve immutable forecasts at their recorded horizon.

Rules (statuses never overlap; only "resolved" is ever scored):
- abstained: the model abstained; counted in coverage, not accuracy.
- invalidated: a recorded invalidation condition triggered before the endpoint.
- resolved: the bar at the recorded endpoint session exists (never a neighbour).
- pending (no outcome yet): the endpoint bar is absent and the grace period of
  MISSING_GRACE_SESSIONS sessions after the endpoint has not elapsed.
- missing: after grace the endpoint bar is absent, but the forecast's source has
  later bars: a gap in the data.
- expired: after grace the source has no bar at or after the endpoint at all (the
  asset was removed, the feed stopped). The forecast closes unscored.
- void: a corporate action without a known price factor falls inside the forecast window
  of an unadjusted stock series, so the return cannot be measured. Closed unscored.
Known split-type factors are applied to the invalidation levels and the return; cash
dividends are not (price return). Nothing is ever forward-filled.
A bar that arrives after a forecast was closed does not reopen it. Outcomes are
inserted once and never updated.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..calendars import CalendarUnknown, calendar_for
from ..clock import utc_iso
from ..data.corporate_actions import effective_actions
from ..data.store import series_basis
from ..db.connection import write_transaction
from ..forecasts.conventions import MISSING_GRACE_SESSIONS, direction_of
from ..forecasts.store import ForecastView


@dataclass
class OutcomeReport:
    resolved: int = 0
    missing: int = 0
    invalidated: int = 0
    abstained: int = 0
    expired: int = 0
    void: int = 0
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
        setattr(rep, outcome["status"], getattr(rep, outcome["status"]) + 1)
    return rep


def _evaluate(conn, f: ForecastView, now: datetime) -> dict | None:
    fid = f["forecast_id"]
    if f["predicted_direction"] == "abstain":
        return {"forecast_id": fid, "status": "abstained", "evaluated_at": utc_iso(now),
                "note": "model abstained; counted in coverage, not accuracy"}
    # Records without a calendar_version predate versioning: resolve them with cal-v1.
    cal = calendar_for(f["asset_class"], "crypto" if f["asset_class"] == "crypto" else _venue_of(conn, f["asset_id"]),
                       version=f["calendar_version"])
    provider = f["reference_source"]
    endpoint = date.fromisoformat(f["endpoint_session"])
    ref_session = date.fromisoformat(f["reference_session"])
    bars = conn.execute(
        "SELECT session_date, close FROM observations WHERE asset_id=? AND provider=? AND session_date > ?"
        " AND session_date <= ? ORDER BY session_date", (f["asset_id"], provider, ref_session.isoformat(),
                                                         endpoint.isoformat())).fetchall()
    unadjusted = f["asset_class"] == "stock" and series_basis(conn, f["asset_id"], provider) == "none"
    window = []
    if unadjusted:
        window = [a for a in effective_actions(conn, f["asset_id"])
                  if ref_session < a.ex_date <= endpoint]
    for a in window:
        if a.affects_price and not a.factor_known:
            return {"forecast_id": fid, "status": "void", "evaluated_at": utc_iso(now),
                    "note": f"{a.action_type} ex {a.ex_date} (record #{a.id}) has no known price factor; "
                            "the outcome cannot be measured"}
    factors = [a for a in window if a.affects_price]

    def factor_at(d: date) -> float:
        out = 1.0
        for a in factors:
            if a.ex_date <= d:
                out *= a.price_factor
        return out

    notes = ["price-adjusted for " + "; ".join(a.label() for a in factors)] if factors else []
    notes += [f"cash dividend ex {a.ex_date} not included (price return)"
              for a in window if a.action_type == "cash_dividend"]
    adj_note = "; ".join(notes) or None

    invalidation = f.json("invalidation_json") or []
    for cond in invalidation:
        kind, level = cond.get("type"), cond.get("level")
        if level is None:
            continue
        for b in bars:
            close = b["close"] / factor_at(date.fromisoformat(b["session_date"]))
            if (kind == "close_below" and close < level) or (kind == "close_above" and close > level):
                return {"forecast_id": fid, "status": "invalidated", "evaluated_at": utc_iso(now),
                        "note": f"{kind} {level} on {b['session_date']}"}
    end_bar = next((b for b in bars if b["session_date"] == endpoint.isoformat()), None)
    if end_bar is None:
        try:
            grace_deadline = cal.session_close_utc(cal.add_sessions(endpoint, MISSING_GRACE_SESSIONS))
        except CalendarUnknown:  # grace runs past the verified range: wait a conservative week
            grace_deadline = cal.session_close_utc(endpoint) + timedelta(days=7)
        if now < grace_deadline:
            return None
        later = conn.execute(
            "SELECT min(session_date) FROM observations WHERE asset_id=? AND provider=? AND session_date > ?"
            " AND observed_at <= ?", (f["asset_id"], provider, endpoint.isoformat(), utc_iso(now))).fetchone()[0]
        if later is not None:
            return {"forecast_id": fid, "status": "missing", "evaluated_at": utc_iso(now),
                    "note": f"no bar at endpoint session {endpoint}; {provider} has data from {later} (gap)"}
        return {"forecast_id": fid, "status": "expired", "evaluated_at": utc_iso(now),
                "note": f"no observation from {provider} at or after endpoint session {endpoint} by the end of "
                        f"the {MISSING_GRACE_SESSIONS}-session grace period; closed unscored"}
    ret = end_bar["close"] / (f["reference_price"] * factor_at(endpoint)) - 1
    realized = direction_of(ret, f["neutral_band"])
    predicted = f["predicted_direction"]
    correct = None if "neutral" in (realized, predicted) else int(predicted == realized)
    return {
        "forecast_id": fid, "status": "resolved", "endpoint_price": end_bar["close"],
        "realized_return": ret, "realized_direction": realized, "is_correct": correct,
        "evaluated_at": utc_iso(now),
        "note": "; ".join(n for n in (None if correct is not None
                                       else "neutral prediction or outcome; reported separately", adj_note) if n) or None,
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


def accuracy_by_segment(conn) -> list[dict]:
    """Directional accuracy of RESOLVED outcomes per (asset class, horizon, model).
    Missing, expired, void, invalidated and abstained records are reported by `summarise`."""
    from .metrics import Scored, score

    rows = conn.execute(
        "SELECT f.asset_class, f.horizon, f.model_id, f.predicted_direction, o.realized_direction,"
        " f.probability_up FROM forecasts f JOIN forecast_outcomes o ON o.forecast_id=f.forecast_id"
        " WHERE o.status='resolved'").fetchall()
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["asset_class"], r["horizon"], r["model_id"]), []).append(
            Scored(r["predicted_direction"], r["realized_direction"], r["probability_up"]))
    return [{"asset_class": cls, "horizon": h, "model": model, "report": score(preds)}
            for (cls, h, model), preds in sorted(groups.items())]


def stale_unresolved(conn, now: datetime) -> int:
    return conn.execute("SELECT count(*) FROM forecasts f LEFT JOIN forecast_outcomes o ON o.forecast_id="
                        "f.forecast_id WHERE o.forecast_id IS NULL AND f.evaluation_deadline < ?",
                        (utc_iso(now - timedelta(days=30)),)).fetchone()[0]
