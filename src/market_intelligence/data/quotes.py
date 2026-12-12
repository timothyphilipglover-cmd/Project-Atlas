"""Live reference quotes (latest only), kept separate from research bars.

A quote is labelled live while it is fresh (younger than LIVE_SECONDS), delayed while it
is younger than DELAYED_SECONDS, and stale after that. Research never reads quotes: all
features and forecasts use completed daily bars only.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from ..clock import parse_utc, utc_iso
from ..registry import AssetKey

LIVE_SECONDS = 20 * 60
DELAYED_SECONDS = 6 * 3600


def refresh_quotes(conn: sqlite3.Connection, enabled, instances: dict, now: datetime) -> int:
    rows = conn.execute("SELECT asset_id FROM assets WHERE status='active' AND source <> 'fixture'").fetchall()
    keys = [AssetKey.from_id(r[0]) for r in rows]
    stored = 0
    for name in enabled:
        if name == "fixture":
            continue
        if name not in instances:
            from ..providers import get_provider
            instances[name] = get_provider(name)
        prov = instances[name]
        if not hasattr(prov, "quotes") or prov.info().state != "active":
            continue
        quotes = prov.quotes([k for k in keys if prov.supports(k)])
        for asset_id, q in quotes.items():
            conn.execute(
                "INSERT INTO quotes_latest (asset_id, provider, price, reference, kind, observed_at, fetched_at,"
                " detail_json) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (asset_id) DO UPDATE SET"
                " provider=excluded.provider, price=excluded.price, reference=excluded.reference,"
                " kind=excluded.kind, observed_at=excluded.observed_at, fetched_at=excluded.fetched_at,"
                " detail_json=excluded.detail_json",
                (asset_id, prov.name, q["price"], q.get("oracle"), "mark", q["observed_at"], utc_iso(now),
                 json.dumps({k: v for k, v in q.items() if k not in ("price", "oracle", "observed_at")})))
            stored += 1
    return stored


def quote_state(observed_at: str | None, now: datetime) -> str:
    if not observed_at:
        return "unavailable"
    age = (now - parse_utc(observed_at)).total_seconds()
    if age <= LIVE_SECONDS:
        return "live"
    if age <= DELAYED_SECONDS:
        return "delayed"
    return "stale"


def latest_quotes(conn: sqlite3.Connection, now: datetime) -> dict[str, dict]:
    out = {}
    for r in conn.execute("SELECT * FROM quotes_latest"):
        d = dict(r)
        d["state"] = quote_state(d["observed_at"], now)
        out[d["asset_id"]] = d
    return out
