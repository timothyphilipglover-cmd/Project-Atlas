"""Lightweight learned candidate: L2 logistic regression with Platt calibration.

Pure Python, deterministic, no third-party dependencies. Standardisation comes
from training rows only. The calibrator (Platt a, b) is fitted on the validation
segment, so the test segment is never used to fit or calibrate anything.
"""

from __future__ import annotations

import math

from ..analysis.features import FEATURES

FEATURE_NAMES = tuple(FEATURES)
IMPUTE = "train_mean"


def vector(snapshot_values: dict) -> list:
    return [snapshot_values.get(n) for n in FEATURE_NAMES]


class Standardizer:
    def __init__(self, means, stds):
        self.means, self.stds = means, stds

    @classmethod
    def fit(cls, rows: list[list]) -> "Standardizer":
        n, d = len(rows), len(rows[0])
        means, stds = [], []
        for j in range(d):
            vals = [r[j] for r in rows if r[j] is not None]
            m = sum(vals) / len(vals) if vals else 0.0
            var = sum((v - m) ** 2 for v in vals) / len(vals) if vals else 0.0
            means.append(m)
            stds.append(math.sqrt(var) or 1.0)
        del n, d
        return cls(means, stds)

    def transform(self, row: list) -> list:
        return [(self.means[j] if v is None else v - self.means[j]) / self.stds[j]
                for j, v in enumerate(row)]

    def to_spec(self):
        return {"means": self.means, "stds": self.stds}

    @classmethod
    def from_spec(cls, spec):
        return cls(spec["means"], spec["stds"])


class LogisticRegression:
    def __init__(self, weights, intercept, standardizer, l2=1.0, lr=0.5, iters=400, imputed=0):
        self.weights, self.intercept, self.standardizer = weights, intercept, standardizer
        self.l2, self.lr, self.iters, self.imputed = l2, lr, iters, imputed

    @classmethod
    def fit(cls, rows: list[list], labels: list[int], l2=1.0, lr=0.5, iters=400) -> "LogisticRegression":
        if len(set(labels)) < 2:
            raise ValueError("training labels contain a single class")
        std = Standardizer.fit(rows)
        X = [std.transform(r) for r in rows]
        imputed = sum(1 for r in rows for v in r if v is None)
        d = len(X[0])
        w, b = [0.0] * d, 0.0
        for _ in range(iters):
            gw, gb = [0.0] * d, 0.0
            for x, y in zip(X, labels):
                p = _sigmoid(b + sum(wi * xi for wi, xi in zip(w, x)))
                err = p - y
                for j in range(d):
                    gw[j] += err * x[j]
                gb += err
            n = len(X)
            w = [wi - lr * (gw[j] / n + l2 * wi / n) for j, wi in enumerate(w)]
            b -= lr * gb / n
        return cls(w, b, std, l2, lr, iters, imputed)

    def logit(self, row: list) -> float:
        x = self.standardizer.transform(row)
        return self.intercept + sum(wi * xi for wi, xi in zip(self.weights, x))

    def probability(self, row: list) -> float:
        return _sigmoid(self.logit(row))

    def to_spec(self) -> dict:
        return {"weights": self.weights, "intercept": self.intercept,
                "standardizer": self.standardizer.to_spec(), "l2": self.l2, "lr": self.lr,
                "iters": self.iters, "features": list(FEATURE_NAMES), "impute": IMPUTE,
                "imputed_at_fit": self.imputed}

    @classmethod
    def from_spec(cls, spec) -> "LogisticRegression":
        return cls(spec["weights"], spec["intercept"], Standardizer.from_spec(spec["standardizer"]),
                   spec.get("l2", 1.0), spec.get("lr", 0.5), spec.get("iters", 400), spec.get("imputed_at_fit", 0))


class PlattCalibrator:
    """p = sigmoid(a * logit + b), fitted on validation logits by gradient descent."""

    def __init__(self, a: float = 1.0, b: float = 0.0):
        self.a, self.b = a, b

    @classmethod
    def fit(cls, logits: list[float], labels: list[int], lr=0.1, iters=500) -> "PlattCalibrator":
        a, b = 1.0, 0.0
        for _ in range(iters):
            ga = gb = 0.0
            for z, y in zip(logits, labels):
                err = _sigmoid(a * z + b) - y
                ga += err * z
                gb += err
            n = len(logits)
            a -= lr * (ga / n + 1e-4 * a)
            b -= lr * gb / n
        return cls(a, b)

    def calibrate(self, logit: float) -> float:
        return _sigmoid(self.a * logit + self.b)

    def to_spec(self):
        return {"a": self.a, "b": self.b}

    @classmethod
    def from_spec(cls, spec):
        return cls(spec["a"], spec["b"]) if spec else None


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)
