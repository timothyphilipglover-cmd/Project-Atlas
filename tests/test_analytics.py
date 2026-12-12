import math
from datetime import date, datetime, timezone

import pytest

from market_intelligence.analysis import indicators as ind
from market_intelligence.analysis.context import group_signals, regimes, split_evidence
from market_intelligence.analysis.features import CRITICAL, FEATURES, feature_table, snapshot
from market_intelligence.clock import FixedClock
from market_intelligence.data.ingest import ingest
from market_intelligence.forecasts.conventions import direction_of, endpoint_session, label
from market_intelligence.calendars import calendar_for
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetSpec

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")


def series(n, start=100.0, step=1.0):
    return [start + step * i for i in range(n)]


# --- indicators against known values ------------------------------------------

def test_sma_and_ema_known_values():
    xs = [1, 2, 3, 4, 5]
    assert ind.sma(xs, 3) == [None, None, 2.0, 3.0, 4.0]
    assert ind.ema(xs, 3) == [None, None, 2.0, 3.0, 4.0]  # linear series: EMA == SMA seed then tracks
    assert ind.ema(xs, 3)[-1] == pytest.approx(4.0)


def test_rsi_all_up_is_100_and_flat_is_50():
    assert ind.rsi(series(30), 14)[-1] == 100.0
    assert ind.rsi([5.0] * 30, 14)[-1] == 50.0
    assert ind.rsi(series(10), 14) == [None] * 10  # lookback boundary


def test_rsi_wilder_reference_value():
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89,
              46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
    assert ind.rsi(closes, 14)[14] == pytest.approx(70.46, abs=0.02)


def test_macd_and_bollinger_consistency():
    xs = [100 + 10 * math.sin(i / 5) for i in range(120)]
    line, sig, hist = ind.macd(xs)
    assert line[25] is not None and sig[33] is not None
    assert hist[-1] == pytest.approx(line[-1] - sig[-1])
    mid, up, low, pct_b, width = ind.bollinger(xs, 20, 2.0)
    assert up[-1] > mid[-1] > low[-1]
    assert 0 <= pct_b[-1] <= 2


def test_atr_and_true_range():
    h, l, c = [11, 12, 13], [9, 10, 11], [10, 11, 12]
    assert ind.true_range(h, l, c) == [2, 2, 2]
    assert ind.atr(h, l, c, 2)[1] == 2.0


def test_returns_vol_and_vwap():
    closes = [100, 110, 99, 108.9]
    lr = ind.log_returns(closes)
    assert lr[1] == pytest.approx(math.log(1.1))
    h = [b * 1.01 for b in closes]
    lo = [b * 0.99 for b in closes]
    v = [1, 1, 1, 1]
    assert ind.rolling_vwap(h, lo, closes, v, 2)[3] == pytest.approx((closes[2] + closes[3]) / 2, abs=0.02)


def test_indicators_are_causal():
    xs = series(300)
    changed = xs[:100] + [x * 3 for x in xs[100:]]
    a, b = ind.rsi(xs, 14), ind.rsi(changed, 14)
    assert a[:101] == b[:101]


# --- as-of features -----------------------------------------------------------

def bar(d, o, h, l, c, v, i):
    from market_intelligence.data.store import StoredBar
    return StoredBar(i, d, datetime(d.year, d.month, d.day, 20, tzinfo=timezone.utc), o, h, l, c, v,
                     "fixture", "synthetic", True, "")


def bars_from(prices):
    cal = calendar_for("stock", "XNAS")
    days = cal.sessions(date(2023, 1, 2), date(2026, 12, 31))[: len(prices)]
    assert len(days) == len(prices)
    return [bar(d, p, p * 1.01, p * 0.99, p, 1000, i) for i, (d, p) in enumerate(zip(days, prices))]


def test_lookback_boundaries_are_explicit():
    table = feature_table(bars_from(series(60)))
    s10 = snapshot(bars_from(series(60)), table, 10)
    assert "close_sma200_ratio" in s10.missing and "sma20_50_ratio" in s10.missing
    assert "rsi14" in s10.missing  # needs 15 bars; index 10 has 11
    assert s10.values["rsi14"] is None
    s30 = snapshot(bars_from(series(60)), table, 30)
    assert s30.values["rsi14"] is not None and s30.values["sma20_50_ratio"] is None
    s49 = snapshot(bars_from(series(60)), table, 49)  # first index with 50 bars
    assert s49.values["sma20_50_ratio"] is not None and "sma20_50_ratio" not in s49.missing
    s59 = snapshot(bars_from(series(60)), table, 59)
    assert s59.missing == ("close_sma200_ratio",)  # 200-bar lookback still unmet
    assert s10.critical_missing == ("sma20_50_ratio", "rsi14", "roc20", "atr14_pct", "rv20")


def test_no_future_information_in_features():
    base = bars_from(series(120))
    altered = list(base)
    # Strongly change everything after index 99.
    for i in range(100, len(altered)):
        altered[i] = bar(altered[i].session_date, 1, 2, 0.5, 1.5, 9, i)
    a, b = feature_table(base), feature_table(altered)
    assert a[:100] == b[:100]
    assert a[100] != b[100]


def test_feature_groups_cover_all_features():
    groups = {g for g, _ in FEATURES.values()}
    assert groups == {"trend", "trend_strength", "momentum", "mean_reversion", "volatility", "volume"}
    assert set(CRITICAL) <= set(FEATURES)


def test_regimes_and_grouped_evidence():
    table = feature_table(bars_from(series(300)))
    bars = bars_from(series(300))
    r = regimes(table, bars, 299)
    assert r["trend"] in ("uptrend", "sideways", "downtrend") and r["method"]
    signals = group_signals(snapshot(bars, table, 299), rs20=0.03)
    groups = [s.group for s in signals]
    assert len(groups) == len(set(groups))  # one signal per correlated group
    up, down = split_evidence(signals, "up")
    assert up and not down  # monotone uptrend: no opposing groups


def test_insufficient_history_marks_missing_not_fake():
    bars = bars_from(series(20))
    s = snapshot(bars, feature_table(bars), 19)
    assert "close_sma200_ratio" in s.missing
    assert s.values["close_sma200_ratio"] is None


# --- conventions --------------------------------------------------------------

def test_endpoint_and_direction_conventions():
    cal = calendar_for("stock", "XNAS")
    assert endpoint_session(cal, date(2025, 6, 27), 1) == date(2025, 6, 30)
    assert direction_of(0.01, 0.0) == "up" and direction_of(-0.01, 0.0) == "down"
    assert direction_of(0.0, 0.0) == "neutral" and direction_of(0.004, 0.005) == "neutral"


def test_label_requires_exact_endpoint_bar(repo, conn):
    repo.add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW), start=date(2025, 6, 1))
    from market_intelligence.data.store import load_series
    bars = load_series(conn, AAPL.asset_id, "fixture")
    by_date = {b.session_date: b for b in bars}
    cal = calendar_for("stock", "XNAS")
    lab = label(by_date, cal, date(2025, 6, 20), 3, 0.0)
    assert lab is not None
    ref, end = by_date[date(2025, 6, 20)], by_date[date(2025, 6, 25)]
    assert lab[1] == pytest.approx(end.close / ref.close - 1)
    missing = dict(by_date)
    del missing[date(2025, 6, 25)]
    assert label(missing, cal, date(2025, 6, 20), 3, 0.0) is None
