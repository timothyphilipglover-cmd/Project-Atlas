"""Offline fixture data. Everything here is demo data, never live."""

from __future__ import annotations

import csv
from pathlib import Path

from ..registry import AssetSpec

FIXTURES_DIR = Path(__file__).parent
SAMPLE_ASSETS = FIXTURES_DIR / "assets_sample.csv"


def read_asset_fixture(path: Path = SAMPLE_ASSETS) -> list[AssetSpec]:
    with open(path, newline="", encoding="utf-8") as fh:
        lines = (line for line in fh if not line.lstrip().startswith("#"))
        return [
            AssetSpec(
                asset_class=row["asset_class"],
                venue=row["venue"],
                symbol=row["symbol"],
                quote_currency=row["quote_currency"],
                name=row.get("name") or None,
                source="fixture",
                provider_symbols={"fixture": row["fixture_symbol"]} if row.get("fixture_symbol") else {},
            )
            for row in csv.DictReader(lines)
        ]
