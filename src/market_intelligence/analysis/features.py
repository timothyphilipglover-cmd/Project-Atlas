"""As-of feature pipeline with explicit lookbacks and correlated feature groups.

`feature_table(bars)` computes every feature for every index using causal
indicators. `snapshot(table, i)` returns the features known at bars[i].observed_at;
any feature whose lookback is not met is None and listed in `missing`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from . import indicators as ind

FEATURE_VERSION = "features-v1"

# name -> (group, minimum number of bars required)
FEATURES: dict[str, tuple[str, int]] = {
    "sma20_50_ratio": ("trend", 50),
    "close_sma200_ratio": ("trend", 200),
    "macd_hist_norm": ("trend", 34),
    "ema10_slope5": ("trend", 15),
    "adx14": ("trend_strength", 28),
    "rsi14": ("momentum", 15),
    "roc5": ("momentum", 6),
    "roc20": ("momentum", 21),
    "bb_pct_b": ("mean_reversion", 20),
    "dist_support20": ("mean_reversion", 21),
    "dist_resistance20": ("mean_reversion", 21),
    "atr14_pct": ("volatility", 14),
    "rv20": ("volatility", 21),
    "bb_width": ("volatility", 20),
    "volume_z20": ("volume", 21),
    "vwap20_dev": ("volume", 20),
}
GROUPS = sorted({g for g, _ in FEATURES.values()})
CRITICAL = ("sma20_50_ratio", "rsi14", "roc20", "atr14_pct", "rv20")


@dataclass(frozen=True)
class FeatureSnapshot:
    as_of: datetime
    session_date: date
    index: int
    close: float
    values: dict
    missing: tuple
    support20: float | None = None
    resistance20: float | None = None
    extras: dict = field(default_factory=dict)

    @property
    def critical_missing(self) -> tuple:
        return tuple(f for f in CRITICAL if self.values.get(f) is None)


def feature_table(bars, periods_per_year: int = 252) -> list[dict]:
    if not bars:
        return []
    o = [b.open for b in bars]
    h = [b.high for b in bars]
    lo = [b.low for b in bars]
    c = [b.close for b in bars]
    v = [b.volume for b in bars]
    sma20, sma50, sma200 = ind.sma(c, 20), ind.sma(c, 50), ind.sma(c, 200)
    _, _, hist = ind.macd(c)
    ema10 = ind.ema(c, 10)
    adx14 = ind.adx(h, lo, c, 14)
    rsi14 = ind.rsi(c, 14)
    roc5, roc20 = ind.roc(c, 5), ind.roc(c, 20)
    _, _, _, pct_b, width = ind.bollinger(c, 20)
    support, resistance = ind.trailing_min(lo, 20), ind.trailing_max(h, 20)
    atr14 = ind.atr(h, lo, c, 14)
    rv20 = ind.realised_vol(c, 20, periods_per_year)
    vol_z = ind.trailing_zscore(v, 20)
    vwap = ind.rolling_vwap(h, lo, c, v, 20)
    del o

    def ratio(a, b):
        return None if a is None or b in (None, 0) else a / b - 1

    rows = []
    for i in range(len(bars)):
        rows.append({
            "sma20_50_ratio": ratio(sma20[i], sma50[i]),
            "close_sma200_ratio": ratio(c[i], sma200[i]),
            "macd_hist_norm": None if hist[i] is None else hist[i] / c[i],
            "ema10_slope5": ratio(ema10[i], ema10[i - 5] if i >= 5 else None),
            "adx14": adx14[i],
            "rsi14": rsi14[i],
            "roc5": roc5[i],
            "roc20": roc20[i],
            "bb_pct_b": pct_b[i],
            "dist_support20": ratio(c[i], support[i]),
            "dist_resistance20": ratio(c[i], resistance[i]),
            "atr14_pct": None if atr14[i] is None else atr14[i] / c[i],
            "rv20": rv20[i],
            "bb_width": width[i],
            "volume_z20": vol_z[i],
            "vwap20_dev": ratio(c[i], vwap[i]),
            "_support20": support[i],
            "_resistance20": resistance[i],
        })
    return rows


def snapshot(bars, table: list[dict], i: int) -> FeatureSnapshot:
    row = table[i]
    values = {}
    for name, (_, lookback) in FEATURES.items():
        values[name] = row[name] if i + 1 >= lookback and row[name] is not None else None
    missing = tuple(n for n, val in values.items() if val is None)
    return FeatureSnapshot(
        as_of=bars[i].observed_at, session_date=bars[i].session_date, index=i, close=bars[i].close,
        values=values, missing=missing, support20=row["_support20"], resistance20=row["_resistance20"],
    )
