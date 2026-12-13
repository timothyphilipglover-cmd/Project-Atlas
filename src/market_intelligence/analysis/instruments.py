"""Analysis assumptions derived from the actual instrument and its venue calendar."""

from __future__ import annotations

from ..calendars import calendar_for
from ..registry import AssetKey

KNOWN_TYPES = {
    "stock", "etf", "crypto_spot", "crypto_perp", "equity_perp", "etf_perp",
    "index_perp", "commodity_perp", "fx_perp", "pre_ipo_perp", "other_perp",
}


def instrument_type_for(conn, key: AssetKey) -> str:
    row = conn.execute("SELECT instrument_type FROM assets WHERE asset_id=?", (key.asset_id,)).fetchone()
    value = row[0] if row else "unspecified"
    return value if value in KNOWN_TYPES else "unspecified"


def peer_group(asset_class: str, instrument_type: str) -> str:
    """Keep distinct instrument types in distinct peer sets."""
    if instrument_type in KNOWN_TYPES:
        return instrument_type
    return {"stock": "listed_stock", "crypto": "crypto_unspecified"}.get(asset_class, "unknown")


def periods_per_year(asset_class: str, venue: str, instrument_type: str) -> float:
    """Annualisation matches the instrument's actual trading calendar."""
    if asset_class == "stock" and instrument_type in ("stock", "etf"):
        return 252.0
    if asset_class == "crypto" and instrument_type == "crypto_spot":
        return 365.0
    calendar = calendar_for(asset_class, venue)
    if calendar.continuous:
        return 365.0
    if calendar.utc_days:
        return 252.0
    return 252.0
