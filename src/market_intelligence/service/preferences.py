"""Locally stored view preferences (`app_settings`): dashboard filters only.

Values are validated against fixed choices; anything else falls back to "all".
"""

from __future__ import annotations

from datetime import datetime

from ..clock import utc_iso

CHOICES = {
    "class_filter": ("all", "stock", "crypto"),
    "state_filter": ("all", "STRONG_BUY", "STRONG_SELL", "HOLD", "NO_ACTION"),
}


def view_preferences(conn) -> dict:
    stored = {r["key"]: r["value"] for r in conn.execute(
        "SELECT key, value FROM app_settings WHERE key IN (?, ?)", tuple(CHOICES))}
    return {k: stored.get(k) if stored.get(k) in choices else "all" for k, choices in CHOICES.items()}


def save_view_preferences(conn, values: dict, now: datetime) -> dict:
    saved = {}
    for key, choices in CHOICES.items():
        if key in values and values[key] in choices:
            conn.execute("INSERT INTO app_settings (key, value, updated_at) VALUES (?,?,?)"
                         " ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                         (key, values[key], utc_iso(now)))
            saved[key] = values[key]
    return saved
