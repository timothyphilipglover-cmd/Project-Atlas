"""Technical indicators on plain float lists. Pure, causal and dependency-free.

Every function returns a list aligned with its input; positions without enough
lookback are None. Value at index i depends only on inputs[0..i].
"""

from __future__ import annotations

import math

Series = list  # list[float | None]


def sma(xs: list[float], n: int) -> Series:
    out: Series = [None] * len(xs)
    total = 0.0
    for i, x in enumerate(xs):
        total += x
        if i >= n:
            total -= xs[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def ema(xs: list[float], n: int) -> Series:
    """EMA seeded with the SMA of the first n values (k = 2/(n+1))."""
    out: Series = [None] * len(xs)
    if len(xs) < n:
        return out
    k = 2 / (n + 1)
    value = sum(xs[:n]) / n
    out[n - 1] = value
    for i in range(n, len(xs)):
        value = xs[i] * k + value * (1 - k)
        out[i] = value
    return out


def _ema_sparse(xs: Series, n: int) -> Series:
    """EMA over a series that starts with None padding."""
    start = next((i for i, x in enumerate(xs) if x is not None), None)
    out: Series = [None] * len(xs)
    if start is None:
        return out
    tail = ema([x for x in xs[start:]], n)
    out[start:] = tail
    return out


def rsi(closes: list[float], n: int = 14) -> Series:
    """Wilder RSI. First value at index n."""
    out: Series = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        ch = closes[i] - closes[i - 1]
        gains += max(ch, 0.0)
        losses += max(-ch, 0.0)
    avg_g, avg_l = gains / n, losses / n
    out[n] = _rsi_value(avg_g, avg_l)
    for i in range(n + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        avg_g = (avg_g * (n - 1) + max(ch, 0.0)) / n
        avg_l = (avg_l * (n - 1) + max(-ch, 0.0)) / n
        out[i] = _rsi_value(avg_g, avg_l)
    return out


def _rsi_value(avg_g: float, avg_l: float) -> float:
    if avg_l == 0:
        return 50.0 if avg_g == 0 else 100.0
    return 100.0 - 100.0 / (1.0 + avg_g / avg_l)


def macd(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef, es = ema(closes, fast), ema(closes, slow)
    line: Series = [f - s if f is not None and s is not None else None for f, s in zip(ef, es)]
    sig = _ema_sparse(line, signal)
    hist: Series = [m - s if m is not None and s is not None else None for m, s in zip(line, sig)]
    return line, sig, hist


def rolling_std(xs: list[float], n: int) -> Series:
    """Population standard deviation over a trailing window including i."""
    out: Series = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        w = xs[i - n + 1: i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / n)
    return out


def bollinger(closes: list[float], n: int = 20, k: float = 2.0):
    mid, sd = sma(closes, n), rolling_std(closes, n)
    upper: Series = [None] * len(closes)
    lower: Series = [None] * len(closes)
    pct_b: Series = [None] * len(closes)
    width: Series = [None] * len(closes)
    for i, (m, s) in enumerate(zip(mid, sd)):
        if m is None:
            continue
        upper[i], lower[i] = m + k * s, m - k * s
        span = upper[i] - lower[i]
        pct_b[i] = (closes[i] - lower[i]) / span if span > 0 else 0.5
        width[i] = span / m if m else None
    return mid, upper, lower, pct_b, width


def true_range(high, low, close) -> list[float]:
    tr = [high[0] - low[0]]
    for i in range(1, len(close)):
        tr.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    return tr


def _wilder(values: list[float], n: int, first_index: int) -> Series:
    """Wilder smoothing; first value = mean of values[first_index-n+1 .. first_index]."""
    out: Series = [None] * len(values)
    if len(values) <= first_index:
        return out
    avg = sum(values[first_index - n + 1: first_index + 1]) / n
    out[first_index] = avg
    for i in range(first_index + 1, len(values)):
        avg = (avg * (n - 1) + values[i]) / n
        out[i] = avg
    return out


def atr(high, low, close, n: int = 14) -> Series:
    return _wilder(true_range(high, low, close), n, n - 1)


def adx(high, low, close, n: int = 14) -> Series:
    """Wilder ADX. First value at index 2n-1."""
    size = len(close)
    out: Series = [None] * size
    if size < 2 * n:
        return out
    plus_dm, minus_dm = [0.0], [0.0]
    for i in range(1, size):
        up, down = high[i] - high[i - 1], low[i - 1] - low[i]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    tr = true_range(high, low, close)
    s_tr, s_p, s_m = _wilder(tr, n, n), _wilder(plus_dm, n, n), _wilder(minus_dm, n, n)
    dx: list[float] = []
    for i in range(n, size):
        if not s_tr[i]:
            dx.append(0.0)
            continue
        pdi, mdi = 100 * s_p[i] / s_tr[i], 100 * s_m[i] / s_tr[i]
        dx.append(0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi))
    smoothed = _wilder(dx, n, n - 1)
    for j, v in enumerate(smoothed):
        out[n + j] = v
    return out


def rolling_vwap(high, low, close, volume, n: int = 20) -> Series:
    """Volume-weighted typical price over n daily bars (a daily-bar approximation,
    not intraday session VWAP)."""
    out: Series = [None] * len(close)
    for i in range(n - 1, len(close)):
        v = sum(volume[i - n + 1: i + 1])
        if v > 0:
            tp = sum((high[j] + low[j] + close[j]) / 3 * volume[j] for j in range(i - n + 1, i + 1))
            out[i] = tp / v
    return out


def roc(closes: list[float], n: int) -> Series:
    return [None if i < n else closes[i] / closes[i - n] - 1 for i in range(len(closes))]


def log_returns(closes: list[float]) -> Series:
    return [None] + [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]


def realised_vol(closes: list[float], n: int = 20, periods_per_year: int = 252) -> Series:
    lr = log_returns(closes)
    out: Series = [None] * len(closes)
    for i in range(n, len(closes)):
        w = lr[i - n + 1: i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / (n - 1)) * math.sqrt(periods_per_year)
    return out


def trailing_zscore(xs: list[float], n: int) -> Series:
    """z of xs[i] versus the previous n values (excludes i)."""
    out: Series = [None] * len(xs)
    for i in range(n, len(xs)):
        w = xs[i - n: i]
        m = sum(w) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / n)
        out[i] = (xs[i] - m) / sd if sd > 0 else 0.0
    return out


def trailing_min(xs: list[float], n: int) -> Series:
    return [None if i < n else min(xs[i - n: i]) for i in range(len(xs))]


def trailing_max(xs: list[float], n: int) -> Series:
    return [None if i < n else max(xs[i - n: i]) for i in range(len(xs))]


def percentile_rank(history: list[float], value: float) -> float:
    if not history:
        raise ValueError("empty history")
    return sum(1 for h in history if h <= value) / len(history)
