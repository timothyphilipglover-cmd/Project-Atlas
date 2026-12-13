"""Transparent relative ranking of data-eligible, non-synthetic instruments."""

from __future__ import annotations

import json
import math
from statistics import median

from .instruments import periods_per_year

COMPONENTS = ("trend_strength", "momentum", "technical_agreement",
              "forecast_uncertainty", "risk_reward", "data_reliability")


def _json_value(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return {} if value is None else value


def _eligible(item):
    forecast = item["forecast"]
    quality = _json_value(forecast.get("data_quality_json"))
    provenance = _json_value(forecast.get("provenance_json"))
    state = forecast.get("decision_state", "LEGACY")
    freshness = item.get("freshness", quality.get("freshness"))
    return (
        state not in ("INSUFFICIENT_DATA", "LEGACY")
        and not forecast.get("is_synthetic")
        and not provenance.get("synthetic", False)
        and quality.get("analysis_eligible") is True
        and freshness == "current"
        and quality.get("data_status") in ("live", "delayed", "historical")
        and not quality.get("critical_missing")
        and "outlier_return" not in quality.get("reference_flags", ())
    )


def _direction(forecast, features):
    direction = forecast.get("predicted_direction")
    if direction in ("up", "down"):
        return direction
    ratio = features.get("sma20_50_ratio")
    if ratio is not None and ratio != 0:
        return "up" if ratio > 0 else "down"
    return None


def _prepare(item, median_width):
    forecast, asset = item["forecast"], item["asset"]
    features = _json_value(forecast.get("features_json"))
    evidence = _json_value(forecast.get("evidence_json"))
    counter = _json_value(forecast.get("counter_evidence_json"))
    quality = _json_value(forecast.get("data_quality_json"))
    direction = _direction(forecast, features)

    adx = features.get("adx14")
    trend = min(max(adx / 50, 0), 1) if adx is not None else 0

    roc, rv = features.get("roc20"), features.get("rv20")
    ppy = periods_per_year(asset.asset_class, asset.venue, asset.instrument_type)
    expected_20d_vol = rv * math.sqrt(20 / ppy) if rv is not None else None
    momentum_z = abs(roc) / expected_20d_vol if roc is not None and expected_20d_vol else None
    momentum = momentum_z / (1 + momentum_z) if momentum_z is not None else 0

    directional = [x for x in evidence + counter
                   if x.startswith(("[trend]", "[momentum]", "[mean_reversion]", "[relative_strength]"))]
    if directional and direction:
        aligned = sum(1 for x in evidence if x.startswith(
            ("[trend]", "[momentum]", "[mean_reversion]", "[relative_strength]")))
        agreement = aligned / len(directional)
    else:
        agreement = 0

    ref = forecast.get("reference_price")
    lo, hi = forecast.get("range_low"), forecast.get("range_high")
    width = ((hi - lo) / ref) if ref and lo is not None and hi is not None and hi >= lo else None
    uncertainty = (median_width / (median_width + width)
                   if width is not None and median_width is not None and median_width + width > 0 else 0)

    support_distance, resistance_distance = features.get("dist_support20"), features.get("dist_resistance20")
    if direction == "up" and support_distance is not None and resistance_distance is not None:
        reward, risk = max(0, -resistance_distance), max(0, support_distance)
    elif direction == "down" and support_distance is not None and resistance_distance is not None:
        reward, risk = max(0, support_distance), max(0, -resistance_distance)
    else:
        reward = risk = None
    ratio = reward / risk if reward is not None and risk and risk > 0 else None
    risk_reward = ratio / (1 + ratio) if ratio is not None else 0

    freshness = item.get("freshness", quality["freshness"])
    status = quality["data_status"]
    reliability = 1.0 if status == "live" else 0.9 if status == "historical" else 0.75
    if quality.get("calendar_note"):
        reliability *= 0.9

    components = {
        "trend_strength": trend, "momentum": momentum, "technical_agreement": agreement,
        "forecast_uncertainty": uncertainty, "risk_reward": risk_reward, "data_reliability": reliability,
    }
    score = 100 * sum(components.values()) / len(COMPONENTS)
    why = [
        f"trend strength ADX {adx:.1f}" if adx is not None else "trend strength unavailable",
        f"momentum ROC20 {roc:+.2%}, {momentum_z:.2f}× estimated 20-session volatility"
        if roc is not None and momentum_z is not None else "momentum unavailable",
        f"technical agreement {agreement:.0%} across {len(directional)} directional groups"
        if directional else "technical agreement unavailable",
        f"historical 10–90% range width {width:.2%} (relative to eligible median)"
        if width is not None else "forecast range unavailable",
        f"local support/resistance reward:risk {ratio:.2f}" if ratio is not None
        else "support/resistance reward:risk unavailable",
        f"data {status}, freshness {freshness}",
    ]
    return {**item, "score": score, "components": components, "explanation": why,
            "ranking_side": direction}


def rank_opportunities(items: list[dict]) -> list[dict]:
    """Rank eligible assets by six equally weighted, disclosed evidence components.

    The resulting score is a sorting aid, not a probability, confidence estimate,
    investment recommendation, or substitute for the stored decision.
    """
    eligible = [item for item in items if _eligible(item)]
    widths = []
    for item in eligible:
        forecast = item["forecast"]
        lo, hi, ref = forecast.get("range_low"), forecast.get("range_high"), forecast.get("reference_price")
        if lo is not None and hi is not None and ref:
            widths.append((hi - lo) / ref)
    median_width = median(widths) if widths else None
    ranked = [_prepare(item, median_width) for item in eligible]
    ranked.sort(key=lambda row: (-row["score"], row["asset"].asset_id))
    for rank, row in enumerate(ranked, start=1):
        row["rank"] = rank
    return ranked
