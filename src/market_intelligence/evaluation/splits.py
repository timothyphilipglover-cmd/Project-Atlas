"""Chronological walk-forward splits with purging.

Samples are labelled by the session index of their outcome. A training label
whose endpoint falls inside (or after) the validation window overlaps it, so it
must be purged: segment boundaries are moved apart by `purge` samples, where
purge >= horizon. The final test segment is never used for fitting or tuning.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Fold:
    index: int
    train: list
    validation: list
    test: list


def purged_split(n: int, purge: int, train_frac: float = 0.6, val_frac: float = 0.2) -> Fold:
    if purge < 0:
        raise ValueError("purge must be >= 0")
    if not 0 < train_frac < 1 or not 0 < val_frac < 1 or train_frac + val_frac >= 1:
        raise ValueError("invalid fractions")
    if n < 50:
        raise ValueError(f"too few samples ({n}) for a split")
    cut1 = int(n * train_frac)
    cut2 = int(n * (train_frac + val_frac))
    train = list(range(0, max(0, cut1 - purge)))
    val_start = cut1
    val = list(range(val_start, max(val_start, cut2 - purge)))
    test_start = cut2
    test = list(range(test_start, n))
    return Fold(0, train, val, test)


def walk_forward(n: int, purge: int, folds: int = 3, min_train_frac: float = 0.5) -> list[Fold]:
    """Expanding-window folds; each fold's test block is never used for fitting.

    Fold k trains on everything before test_k (minus purge), validates on the
    block just before test_k, and tests on test_k.
    """
    if folds < 1:
        raise ValueError("folds must be >= 1")
    first_test = int(n * min_train_frac)
    if first_test < purge + 50:
        raise ValueError(f"too few samples ({n}) for {folds} folds")
    block = (n - first_test) // folds
    out = []
    for k in range(folds):
        t0 = first_test + k * block
        t1 = n if k == folds - 1 else t0 + block
        val_end = t0 - purge
        val_start = max(0, val_end - max(50, block // 2))
        train_end = val_start - purge
        out.append(Fold(k, list(range(0, max(0, train_end))), list(range(val_start, max(val_start, val_end))),
                        list(range(t0, t1))))
    return out


def assert_no_overlap(fold: Fold, label_span: int) -> None:
    """Raise if any training/validation sample could answer from a period that
    overlaps the later segment (a cheap structural leakage check)."""
    for earlier, later in ((fold.train, fold.validation), (fold.validation, fold.test), (fold.train, fold.test)):
        if not earlier or not later:
            continue
        if max(earlier) + label_span >= min(later):
            raise ValueError(f"overlap: {max(earlier)}+{label_span} reaches {min(later)}")
