"""Regime descriptors and grouped evidence, computed only from as-of data.

Regimes are overlapping characteristics (trend, volatility, liquidity), not one
exclusive category. Evidence is aggregated per correlated feature GROUP so that
several related indicators count as one piece of evidence, not many.
"""

from __future__ import annotations

from dataclasses import dataclass

from .features import FeatureSnapshot
from .indicators import percentile_rank

MIN_REGIME_HISTORY = 60


def regimes(table: list[dict], bars, i: int) -> dict:
    row = table[i]
    ratio, adx = row["sma20_50_ratio"], row["adx14"]
    if ratio is None or adx is None:
        trend = "unknown"
    elif adx >= 20 and ratio > 0.01:
        trend = "uptrend"
    elif adx >= 20 and ratio < -0.01:
        trend = "downtrend"
    else:
        trend = "sideways"

    def bucket(values, current):
        hist = [x for x in values if x is not None]
        if current is None or len(hist) < MIN_REGIME_HISTORY:
            return "unknown", None
        p = percentile_rank(hist, current)
        return ("low" if p < 1 / 3 else "high" if p > 2 / 3 else "normal"), round(p, 3)

    lo = max(0, i - 250)
    vol_label, vol_p = bucket([table[j]["rv20"] for j in range(lo, i)], row["rv20"])
    vols = [b.volume for b in bars[max(0, i - 19): i + 1]]
    avg20 = sum(vols) / len(vols) if len(vols) == 20 else None
    hist_avgs = []
    for j in range(max(20, lo), i):
        w = [b.volume for b in bars[j - 19: j + 1]]
        hist_avgs.append(sum(w) / 20)
    liq_label, liq_p = bucket(hist_avgs, avg20)
    return {
        "trend": trend, "volatility": vol_label, "volatility_pctile": vol_p,
        "liquidity": liq_label, "liquidity_pctile": liq_p, "method": "as-of trailing 250 sessions",
    }


@dataclass(frozen=True)
class GroupSignal:
    group: str
    direction: str  # bullish | bearish | neutral | unknown | descriptive
    summary: str


def group_signals(snap: FeatureSnapshot, rs20: float | None = None) -> list[GroupSignal]:
    v = snap.values
    out: list[GroupSignal] = []

    trend_parts = [v["sma20_50_ratio"], v["macd_hist_norm"], v["ema10_slope5"]]
    if any(x is None for x in trend_parts):
        out.append(GroupSignal("trend", "unknown", "insufficient history for trend features"))
    else:
        score = sum((x > 0) - (x < 0) for x in trend_parts)
        strength = "" if v["adx14"] is None else f", ADX {v['adx14']:.0f}"
        d = "bullish" if score >= 2 else "bearish" if score <= -2 else "neutral"
        out.append(GroupSignal("trend", d, f"SMA20/50 {v['sma20_50_ratio']:+.2%}, MACD hist "
                                           f"{'+' if v['macd_hist_norm'] > 0 else '-'}, EMA10 slope "
                                           f"{v['ema10_slope5']:+.2%}{strength}"))

    if v["rsi14"] is None or v["roc20"] is None:
        out.append(GroupSignal("momentum", "unknown", "insufficient history for momentum"))
    else:
        r, m = v["rsi14"], v["roc20"]
        d = "bullish" if r > 55 and m > 0 else "bearish" if r < 45 and m < 0 else "neutral"
        note = " (overbought)" if r > 70 else " (oversold)" if r < 30 else ""
        out.append(GroupSignal("momentum", d, f"RSI14 {r:.0f}{note}, 20-period return {m:+.2%}"))

    if v["bb_pct_b"] is None:
        out.append(GroupSignal("mean_reversion", "unknown", "insufficient history for bands"))
    else:
        b = v["bb_pct_b"]
        d = "bearish" if b > 1 else "bullish" if b < 0 else "neutral"
        out.append(GroupSignal("mean_reversion", d, f"Bollinger %B {b:.2f}"
                               + (" (above upper band: stretched)" if b > 1 else
                                  " (below lower band: stretched)" if b < 0 else "")))

    if v["rv20"] is not None and v["atr14_pct"] is not None:
        out.append(GroupSignal("volatility", "descriptive",
                               f"realised vol {v['rv20']:.0%} ann., ATR {v['atr14_pct']:.2%} of price"))
    if v["volume_z20"] is not None:
        out.append(GroupSignal("volume", "descriptive", f"volume z-score {v['volume_z20']:+.1f}"))
    if rs20 is None:
        out.append(GroupSignal("relative_strength", "unknown", "no same-class peers for context"))
    else:
        d = "bullish" if rs20 > 0.02 else "bearish" if rs20 < -0.02 else "neutral"
        out.append(GroupSignal("relative_strength", d, f"20-period return vs class median {rs20:+.2%}"))
    return out


def split_evidence(signals: list[GroupSignal], direction: str) -> tuple[list[str], list[str]]:
    """Evidence = groups agreeing with the predicted direction; counter = opposing groups."""
    want = {"up": "bullish", "down": "bearish"}.get(direction)
    against = {"up": "bearish", "down": "bullish"}.get(direction)
    ev = [f"[{s.group}] {s.summary}" for s in signals if s.direction == want]
    counter = [f"[{s.group}] {s.summary}" for s in signals if s.direction == against]
    if direction not in ("up", "down"):
        ev = [f"[{s.group}] {s.summary}" for s in signals if s.direction in ("bullish", "bearish")]
    return ev, counter
