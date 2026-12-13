from types import SimpleNamespace

import pytest

from market_intelligence.analysis.instruments import peer_group, periods_per_year
from market_intelligence.analysis.ranking import COMPONENTS, rank_opportunities


def opportunity(asset_id="stock:XNAS:TEST:USD", freshness="current", **overrides):
    asset_class, venue, _, _ = asset_id.split(":")
    asset = SimpleNamespace(
        asset_id=asset_id, asset_class=asset_class, venue=venue, instrument_type="stock",
    )
    forecast = {
        "decision_state": "NO_ACTION",
        "is_synthetic": 0,
        "provenance_json": {"synthetic": False},
        "data_quality_json": {
            "freshness": "current", "data_status": "historical", "critical_missing": [],
            "reference_flags": [], "calendar_note": None, "analysis_eligible": True,
        },
        "features_json": {
            "adx14": 25, "roc20": 0.1, "rv20": 0.5, "sma20_50_ratio": 0.1,
            "dist_support20": 0.05, "dist_resistance20": 0.1,
        },
        "evidence_json": ["[trend] up", "[momentum] up"],
        "counter_evidence_json": [],
        "predicted_direction": "up",
        "reference_price": 100.0,
        "range_low": 90.0,
        "range_high": 110.0,
        **overrides,
    }
    return {"asset": asset, "forecast": forecast, "freshness": freshness}


def test_ranking_explains_each_disclosed_component_and_is_not_a_probability():
    rows = rank_opportunities([opportunity()])
    assert len(rows) == 1
    result = rows[0]
    assert result["rank"] == 1 and 0 <= result["score"] <= 100
    assert tuple(result["components"]) == COMPONENTS
    assert len(result["explanation"]) == len(COMPONENTS)
    assert "relative rank, not confidence" not in result  # no success-shaped probability field
    assert result["ranking_side"] == "up"


@pytest.mark.parametrize("changes", [
    {"is_synthetic": 1},
    {"provenance_json": {"synthetic": True}},
    {"decision_state": "INSUFFICIENT_DATA"},
    {"freshness": "stale"},
    {"data_quality_json": {"freshness": "current", "data_status": "unavailable"}},
    {"data_quality_json": {"freshness": "current", "data_status": "historical",
                           "critical_missing": ["sma20_50"]}},
    {"data_quality_json": {"freshness": "current", "data_status": "historical",
                           "reference_flags": ["outlier_return"]}},
])
def test_ranking_excludes_ineligible_inputs(changes):
    assert rank_opportunities([opportunity(**changes)]) == []


def test_rank_uses_current_freshness_and_excludes_legacy_decisions():
    stale = opportunity()
    stale["freshness"] = "stale"
    legacy = opportunity(decision_state="LEGACY")
    assert rank_opportunities([stale, legacy]) == []


def test_annualisation_and_peer_groups_follow_instrument_and_calendar():
    assert periods_per_year("stock", "XNAS", "stock") == 252
    assert periods_per_year("stock", "ARCX", "etf") == 252
    assert periods_per_year("crypto", "COINBASE", "crypto_spot") == 365
    assert periods_per_year("crypto", "HLXYZ", "equity_perp") == 252
    assert periods_per_year("crypto", "BINANCE", "crypto_perp") == 365
    assert peer_group("crypto", "equity_perp") != peer_group("crypto", "crypto_perp")
    assert peer_group("stock", "etf") != peer_group("stock", "stock")
