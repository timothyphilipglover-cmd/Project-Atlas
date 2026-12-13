"""Forecast persistence. Forecasts are immutable; changes are linked revisions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass

from ..db.connection import write_transaction


def forecast_id(asset_id: str, horizon: int, as_of: str, model_id: str, version: str, revision: int = 0) -> str:
    raw = f"{asset_id}|{horizon}|{as_of}|{model_id}|{version}|{revision}"
    return "fc_" + hashlib.sha256(raw.encode()).hexdigest()[:20]


JSON_FIELDS = ("features_json", "evidence_json", "counter_evidence_json", "regime_json",
               "data_quality_json", "invalidation_json", "trader_inputs_json", "provenance_json")


def insert_forecast(conn: sqlite3.Connection, record: dict) -> bool:
    """Insert; returns False if an identical forecast key already exists (idempotent)."""
    rec = dict(record)
    for f in JSON_FIELDS:
        if f in rec and rec[f] is not None and not isinstance(rec[f], str):
            rec[f] = json.dumps(rec[f], sort_keys=True, default=str)
    rec.setdefault("forecast_id", forecast_id(rec["asset_id"], rec["horizon"], rec["as_of"],
                                              rec["model_id"], rec["model_version"], rec.get("revision", 0)))
    exists = conn.execute("SELECT 1 FROM forecasts WHERE forecast_id=?", (rec["forecast_id"],)).fetchone()
    if exists:
        return False
    cols = ",".join(rec)
    conn.execute(f"INSERT INTO forecasts ({cols}) VALUES ({','.join('?' * len(rec))})", tuple(rec.values()))
    return True


@dataclass(frozen=True)
class ForecastView:
    row: sqlite3.Row

    def __getitem__(self, k):
        return self.row[k]

    def keys(self):
        return self.row.keys()

    def get(self, key, default=None):
        return self.row[key] if key in self.row.keys() else default

    def json(self, field: str):
        v = self.row[field]
        return json.loads(v) if v else None

    def to_dict(self) -> dict:
        d = {k: self.row[k] for k in self.row.keys()}
        for f in JSON_FIELDS:
            if f in d and d[f]:
                d[f] = json.loads(d[f])
        return d


def get_forecast(conn, fid: str) -> ForecastView | None:
    r = conn.execute("SELECT * FROM forecasts WHERE forecast_id=?", (fid,)).fetchone()
    return ForecastView(r) if r else None


def latest_forecasts(conn, asset_id: str | None = None, role: str = "active", limit: int = 200) -> list[ForecastView]:
    """Latest forecast per (asset, horizon) for the given model role."""
    sql = """
        SELECT f.* FROM forecasts f
        JOIN (SELECT asset_id, horizon, max(as_of) AS m FROM forecasts WHERE model_role=? GROUP BY asset_id, horizon) x
          ON f.asset_id = x.asset_id AND f.horizon = x.horizon AND f.as_of = x.m
        WHERE f.model_role = ? {extra}
        ORDER BY f.asset_id, f.horizon, f.revision DESC LIMIT ?"""
    params: list = [role, role]
    extra = ""
    if asset_id:
        extra = "AND f.asset_id = ?"
        params.append(asset_id)
    params.append(limit)
    rows = conn.execute(sql.format(extra=extra), params).fetchall()
    seen, out = set(), []
    for r in rows:
        k = (r["asset_id"], r["horizon"])
        if k not in seen:
            seen.add(k)
            out.append(ForecastView(r))
    return out


def revise(conn, original_id: str, changes: dict, reason: str) -> str:
    """Create a new linked revision; the original row is never modified."""
    orig = get_forecast(conn, original_id)
    if orig is None:
        raise LookupError(original_id)
    rec = {k: orig.row[k] for k in orig.row.keys()}
    rev = conn.execute("SELECT max(revision) FROM forecasts WHERE asset_id=? AND horizon=? AND as_of=?"
                       " AND model_id=? AND model_version=?",
                       (rec["asset_id"], rec["horizon"], rec["as_of"], rec["model_id"],
                        rec["model_version"])).fetchone()[0] + 1
    rec.update(changes)
    rec.update(revision=rev, revision_reason=reason, supersedes_forecast_id=original_id)
    rec["forecast_id"] = forecast_id(rec["asset_id"], rec["horizon"], rec["as_of"], rec["model_id"],
                                     rec["model_version"], rev)
    with write_transaction(conn):
        insert_forecast(conn, rec)
    return rec["forecast_id"]


def state_changes(conn, limit: int = 20, asset_id: str | None = None, horizon: int | None = 1) -> list[dict]:
    """Research-state transitions of the active model, newest first (from the immutable history)."""
    where, params = ["model_role = 'active'"], []
    if asset_id:
        where.append("asset_id = ?")
        params.append(asset_id)
    if horizon:
        where.append("horizon = ?")
        params.append(horizon)
    sql = ("SELECT asset_id, horizon, as_of, decision_state AS research_state, prev_state, forecast_id,"
           " reference_price, state_reason"
           " FROM (SELECT asset_id, horizon, as_of,"
           " CASE WHEN decision_state='LEGACY' THEN research_state ELSE decision_state END AS decision_state,"
           " forecast_id, reference_price, state_reason,"
           " LAG(CASE WHEN decision_state='LEGACY' THEN research_state ELSE decision_state END)"
           " OVER (PARTITION BY asset_id, horizon ORDER BY as_of, revision) AS prev_state"
           f" FROM forecasts WHERE {' AND '.join(where)})"
           " WHERE prev_state IS NOT NULL AND prev_state <> decision_state ORDER BY as_of DESC LIMIT ?")
    return [dict(r) for r in conn.execute(sql, (*params, limit))]


def forecast_history(conn, asset_id: str, horizon: int = 1, limit: int = 30) -> list[dict]:
    """Recent active forecasts for one asset and horizon, newest first."""
    return [dict(r) for r in conn.execute(
        "SELECT forecast_id, as_of, CASE WHEN decision_state='LEGACY' THEN research_state "
        "ELSE decision_state END AS research_state, predicted_direction, probability_up, probability_status,"
        " reference_price, state_reason FROM forecasts WHERE asset_id=? AND horizon=? AND model_role='active'"
        " ORDER BY as_of DESC, revision DESC LIMIT ?", (asset_id, horizon, limit))]
