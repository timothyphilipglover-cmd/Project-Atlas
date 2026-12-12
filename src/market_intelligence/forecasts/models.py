"""Forecast models. Transparent baselines first; learned models live in
evaluation/ and plug in through the same interface.

A model sees a SeriesContext containing only bars observable at the forecast
time. Probabilities are reported only when a calibration fitted on data unseen
during training exists; otherwise probability_status = "not_calibrated" and the
probability field stays empty (raw scores are kept separately, clearly labelled).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..calendars import Calendar
from .conventions import direction_of, label

MIN_FREQUENCY_SAMPLES = 60


@dataclass(frozen=True)
class SeriesContext:
    bars: list  # observable bars, chronological
    table: list  # feature table aligned with bars
    calendar: Calendar
    band: float
    asset_class: str
    extras: dict = field(default_factory=dict)

    @property
    def i(self) -> int:
        return len(self.bars) - 1

    @property
    def by_date(self) -> dict:
        return {b.session_date: b for b in self.bars}


@dataclass(frozen=True)
class Prediction:
    direction: str  # up | down | neutral | abstain
    probability_up: float | None = None
    probability_status: str = "not_calibrated"
    raw_score: float | None = None
    note: str = ""


class PersistenceBaseline:
    """Predicts the direction of the most recent n-period return will persist."""

    model_id = "baseline_persistence"
    version = "1"
    description = "sign of the trailing n-period return"

    def predict(self, ctx: SeriesContext, n: int) -> Prediction:
        if len(ctx.bars) <= n:
            return Prediction("abstain", note="insufficient history")
        past = ctx.bars[-1 - n]
        r = ctx.bars[-1].close / past.close - 1
        return Prediction(direction_of(r, ctx.band), raw_score=r,
                          note=f"trailing {n}-period return {r:+.2%}")


class ClassFrequencyBaseline:
    """Predicts the historically more frequent direction for this asset/horizon,
    using only labels whose endpoint was already observable."""

    model_id = "baseline_class_frequency"
    version = "1"
    description = "majority historical direction (as-of labels only)"

    def predict(self, ctx: SeriesContext, n: int) -> Prediction:
        by_date, cal = ctx.by_date, ctx.calendar
        last = ctx.bars[-1].session_date
        ups = downs = 0
        for b in ctx.bars:
            lab = label(by_date, cal, b.session_date, n, ctx.band)
            if lab is None or lab[2].session_date > last:
                continue
            ups += lab[0] == "up"
            downs += lab[0] == "down"
        total = ups + downs
        if total < MIN_FREQUENCY_SAMPLES:
            return Prediction("abstain", note=f"only {total} historical labels")
        freq = ups / total
        d = "up" if freq > 0.5 else "down" if freq < 0.5 else "neutral"
        return Prediction(d, raw_score=freq, note=f"historical up-frequency {freq:.1%} (n={total}); "
                                                  "frequency, not a calibrated probability")


BASELINES = {m.model_id: m for m in (PersistenceBaseline(), ClassFrequencyBaseline())}
DEFAULT_MODEL_ID = PersistenceBaseline.model_id
