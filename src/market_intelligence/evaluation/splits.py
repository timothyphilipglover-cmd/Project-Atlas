"""Chronological walk-forward splits, purged by TIME.

Every sample has an `as_of` time (when its features were known) and a
`label_at` time (when its outcome became known). Samples from several assets
share timestamps, and different venues close at different instants, so:

- segment boundaries are placed on the sorted DISTINCT `as_of` instants, so a
  timestamp is never split across segments;
- an earlier-segment sample is kept only if its label was known strictly before
  the next segment's first forecast time, and, with `embargo` > 0, that many
  distinct instants earlier still.

Row positions are never used as a proxy for time. (Audit finding A1: a purge
counted in rows leaks when assets are pooled, because one date holds many rows.)
Every fold is checked by `assert_no_overlap` before it is returned.
"""

from __future__ import annotations

from dataclasses import dataclass, field

MIN_BLOCK_DATES = 5


class LeakageError(ValueError):
    """An earlier segment's label is not known before a later segment starts."""


@dataclass(frozen=True)
class Fold:
    index: int
    train: list
    validation: list
    test: list
    purged: dict = field(default_factory=dict)


def walk_forward(as_of: list, label_at: list, folds: int = 3, test_frac: float = 0.3,
                 val_share: float = 0.25, embargo: int = 0) -> list[Fold]:
    """Expanding-window folds over distinct `as_of` instants.

    The last `test_frac` of instants is cut into `folds` consecutive test blocks.
    For each block, validation is the last `val_share` of the instants before it
    and training is everything earlier; both are then purged by label time.
    A test block is never used for fitting or calibration in its own fold.
    """
    if len(as_of) != len(label_at):
        raise ValueError("as_of and label_at must be aligned")
    if folds < 1:
        raise ValueError("folds must be >= 1")
    if not 0 < test_frac < 1 or not 0 < val_share < 1:
        raise ValueError("test_frac and val_share must be between 0 and 1")
    if embargo < 0:
        raise ValueError("embargo must be >= 0")
    times = sorted(set(as_of))
    n = len(times)
    position = {t: i for i, t in enumerate(times)}
    by_position: list[list[int]] = [[] for _ in range(n)]
    for i, t in enumerate(as_of):
        by_position[position[t]].append(i)

    first_test = int(round(n * (1 - test_frac), 9))
    block = (n - first_test) // folds
    if block < MIN_BLOCK_DATES:
        raise ValueError(f"too few dates ({n}) for {folds} folds")

    def members(lo: int, hi: int) -> list[int]:
        return [i for p in range(lo, hi) for i in by_position[p]]

    out = []
    for k in range(folds):
        t0 = first_test + k * block
        t1 = n if k == folds - 1 else t0 + block
        v0 = t0 - int(t0 * val_share)
        if t0 - v0 < MIN_BLOCK_DATES or v0 - embargo < MIN_BLOCK_DATES:
            raise ValueError(f"too few dates ({n}) for {folds} folds")
        train_cut = times[v0 - embargo]   # train labels must be known before this
        val_cut = times[t0 - embargo]     # validation labels must be known before this
        train_all, val_all = members(0, v0), members(v0, t0)
        train = [i for i in train_all if label_at[i] < train_cut]
        validation = [i for i in val_all if label_at[i] < val_cut]
        fold = Fold(k, train, validation, members(t0, t1),
                    {"train": len(train_all) - len(train), "validation": len(val_all) - len(validation)})
        assert_no_overlap(fold, as_of, label_at)
        out.append(fold)
    return out


def assert_no_overlap(fold: Fold, as_of: list, label_at: list) -> None:
    """Raise LeakageError unless every earlier-segment label was known strictly
    before the later segment's first forecast time."""
    pairs = (("train", fold.train, fold.validation), ("validation", fold.validation, fold.test),
             ("train", fold.train, fold.test))
    for name, earlier, later in pairs:
        if not earlier or not later:
            continue
        last_label = max(label_at[i] for i in earlier)
        first_forecast = min(as_of[i] for i in later)
        if last_label >= first_forecast:
            raise LeakageError(f"fold {fold.index}: a {name} label known at {last_label} is not before "
                               f"the next segment starts at {first_forecast}")
