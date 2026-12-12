"""Bounded research-candidate queue and history (audit A6).

Stage-1 screening ranks assets for optional deeper research. Two capacities:
- live queue: at most `queue_max` rows are 'queued' at any time, across runs. A
  newer screening of an asset supersedes its older queued row ('skipped'); queued
  rows beyond capacity, oldest screening first, become 'dropped'.
- history: at most `history_max` rows in total. Pruning deletes the least useful
  rows first ('dropped', then 'skipped', then 'done'; oldest first) and never the
  live queue or any asset's newest screening, so recent history survives.
Candidates are research prompts, not signals. Must run inside the caller's
transaction.
"""

from __future__ import annotations

import json
from datetime import datetime

from ..clock import utc_iso


def record_candidates(conn, run_id: str, ranked: list[tuple[str, list, str]], now: datetime,
                      queue_max: int, history_max: int) -> list[str]:
    """`ranked`: (asset_id, reasons, bar_as_of) best first. Returns the queued asset ids."""
    stamp = utc_iso(now)
    queued = []
    for rank, (asset_id, reasons, bar_as_of) in enumerate(ranked):
        status = "queued" if rank < queue_max else "dropped"
        # Re-screening the same bar refreshes its row unless it was already researched.
        conn.execute(
            "INSERT INTO research_candidates (run_id, asset_id, as_of, reasons, status, updated_at)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT (asset_id, as_of) DO UPDATE SET run_id=excluded.run_id,"
            " reasons=excluded.reasons, status=excluded.status, updated_at=excluded.updated_at"
            " WHERE research_candidates.status <> 'done'",
            (run_id, asset_id, bar_as_of, json.dumps(reasons), status, stamp))
        if status == "queued":
            queued.append(asset_id)
            conn.execute("UPDATE research_candidates SET status='skipped', updated_at=? WHERE asset_id=?"
                         " AND status='queued' AND as_of < ?", (stamp, asset_id, bar_as_of))
    conn.execute(
        "UPDATE research_candidates SET status='dropped', updated_at=? WHERE status='queued' AND id NOT IN"
        " (SELECT id FROM research_candidates WHERE status='queued' ORDER BY updated_at DESC, id ASC LIMIT ?)",
        (stamp, queue_max))
    _prune(conn, history_max)
    return [a for a in queued if conn.execute(
        "SELECT 1 FROM research_candidates WHERE asset_id=? AND status='queued'", (a,)).fetchone()]


def _prune(conn, history_max: int) -> int:
    total = conn.execute("SELECT count(*) FROM research_candidates").fetchone()[0]
    excess = total - history_max
    if excess <= 0:
        return 0
    cur = conn.execute(
        "DELETE FROM research_candidates WHERE id IN (SELECT c.id FROM research_candidates c"
        " WHERE c.status <> 'queued' AND c.as_of < (SELECT max(n.as_of) FROM research_candidates n"
        " WHERE n.asset_id = c.asset_id)"
        " ORDER BY CASE c.status WHEN 'dropped' THEN 0 WHEN 'skipped' THEN 1 ELSE 2 END, c.updated_at, c.id"
        " LIMIT ?)", (excess,))
    return cur.rowcount

