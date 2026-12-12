"""Evaluation metrics, all deterministic and dependency-free.

Classes: up (1) and down (0); neutral outcomes are counted separately and never
enter accuracy, precision or the confusion matrix. Sparse segments (fewer than
MIN_SAMPLES) are flagged and must not be interpreted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

MIN_SAMPLES = 200
RELIABILITY_BINS = 10


@dataclass
class Scored:
    predicted: str  # up | down | neutral (abstain excluded)
    realized: str  # up | down | neutral
    probability_up: float | None = None
    asset_id: str = ""


@dataclass
class Report:
    samples: int = 0
    coverage: float = 0.0
    evaluated: int = 0  # up/down predictions with up/down outcomes
    neutral_predictions: int = 0
    neutral_outcomes: int = 0
    accuracy: float | None = None
    accuracy_ci: tuple | None = None
    precision_up: float | None = None
    recall_up: float | None = None
    false_positives: int = 0
    false_negatives: int = 0
    confusion: dict = field(default_factory=dict)
    brier: float | None = None
    log_loss: float | None = None
    calibration_error: float | None = None
    reliability: list = field(default_factory=list)
    sparse: bool = False
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        del d["notes"]
        return d


def wilson(successes: int, n: int, z: float = 1.96) -> tuple | None:
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4))


def score(predictions: list[Scored]) -> Report:
    """predictions: every non-abstain forecast in the segment (coverage denominator)."""
    total = len(predictions)
    rep = Report(samples=total)
    if total == 0:
        rep.notes.append("no predictions")
        return rep
    rep.coverage = round(sum(1 for p in predictions if p.predicted in ("up", "down")) / total, 4)
    rep.neutral_predictions = sum(1 for p in predictions if p.predicted == "neutral")
    rep.neutral_outcomes = sum(1 for p in predictions if p.realized == "neutral")
    conf = {k: 0 for k in ("tp", "tn", "fp", "fn")}
    prob_pairs = []
    for p in predictions:
        if p.predicted not in ("up", "down"):
            continue
        if p.realized == "neutral":
            continue  # reported separately, never scored
        hit = p.predicted == p.realized
        if p.predicted == "up":
            conf["tp" if hit else "fp"] += 1
        else:
            conf["tn" if hit else "fn"] += 1
        if p.probability_up is not None:
            prob_pairs.append((p.probability_up, 1 if p.realized == "up" else 0))
    rep.confusion = conf
    rep.evaluated = sum(conf.values())
    rep.false_positives, rep.false_negatives = conf["fp"], conf["fn"]
    if rep.evaluated:
        rep.accuracy = round((conf["tp"] + conf["tn"]) / rep.evaluated, 4)
        rep.accuracy_ci = wilson(conf["tp"] + conf["tn"], rep.evaluated)
        rep.precision_up = round(conf["tp"] / (conf["tp"] + conf["fp"]), 4) if conf["tp"] + conf["fp"] else None
        rep.recall_up = round(conf["tp"] / (conf["tp"] + conf["fn"]), 4) if conf["tp"] + conf["fn"] else None
    if prob_pairs:
        base_rate = sum(y for _, y in prob_pairs) / len(prob_pairs)
        rep.brier = round(sum((p - y) ** 2 for p, y in prob_pairs) / len(prob_pairs), 6)
        eps = 1e-15
        rep.log_loss = round(-sum(y * math.log(max(eps, p)) + (1 - y) * math.log(max(eps, 1 - p))
                                 for p, y in prob_pairs) / len(prob_pairs), 6)
        rep.reliability = reliability(prob_pairs)
        rep.calibration_error = round(sum(r["count"] / len(prob_pairs) * abs(r["observed"] - r["predicted"])
                                          for r in rep.reliability if r["count"]), 6)
        rep.notes.append(f"base rate of up outcomes = {base_rate:.3f} (compare against accuracy)")
    rep.sparse = rep.evaluated < MIN_SAMPLES
    if rep.sparse:
        rep.notes.append(f"sparse: {rep.evaluated} scored samples < {MIN_SAMPLES}; not interpretable")
    return rep


def reliability(prob_pairs: list[tuple], bins: int = RELIABILITY_BINS) -> list[dict]:
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(p, y) for p, y in prob_pairs if (lo <= p < hi) or (b == bins - 1 and p == 1.0)]
        if not sel:
            out.append({"bin": b, "range": [lo, hi], "count": 0, "predicted": 0.0, "observed": 0.0})
            continue
        out.append({"bin": b, "range": [lo, hi], "count": len(sel),
                    "predicted": round(sum(p for p, _ in sel) / len(sel), 4),
                    "observed": round(sum(y for _, y in sel) / len(sel), 4)})
    return out


def matched(pairs: list[tuple]) -> list[tuple]:
    """Keep only keys where BOTH entries exist (matched-sample comparison)."""
    return [(a, b) for a, b in pairs if a is not None and b is not None]


def _scorable(s: Scored) -> bool:
    return s.predicted in ("up", "down") and s.realized in ("up", "down")


def compare_best(candidate: list[Scored], baselines: dict[str, list[Scored]]) -> dict:
    """Candidate vs the STRONGEST baseline, on samples every model scored.

    Lists are aligned (index i is the same sample for every model). Only samples
    where the candidate and all baselines made a directional call on a directional
    outcome are compared, so no model is judged on a selected subset.
    """
    n = len(candidate)
    if any(len(b) != n for b in baselines.values()):
        raise ValueError("candidate and baseline predictions must be aligned")
    matched = [i for i in range(n)
               if _scorable(candidate[i]) and all(_scorable(b[i]) for b in baselines.values())]

    def acc(preds: list[Scored]):
        if not matched:
            return None
        return round(sum(preds[i].predicted == preds[i].realized for i in matched) / len(matched), 4)

    accs = {name: acc(b) for name, b in baselines.items()}
    cand = acc(candidate)
    best = max(accs, key=lambda k: -1 if accs[k] is None else accs[k]) if accs else None
    base_acc = accs.get(best) if best else None
    return {
        "matched_samples": len(matched), "baselines": accs, "best_baseline": best,
        "baseline_accuracy": base_acc, "candidate_accuracy": cand,
        "delta": None if cand is None or base_acc is None else round(cand - base_acc, 4),
        "sparse": len(matched) < MIN_SAMPLES,
    }


def compare(base: Report, candidate: Report) -> dict:
    """Candidate vs baseline difference, with a plain-language caveat."""
    if base.sparse or candidate.sparse:
        verdict = "insufficient samples"
    elif base.accuracy is None or candidate.accuracy is None:
        verdict = "no scored samples"
    else:
        delta = candidate.accuracy - base.accuracy
        verdict = "candidate better" if delta > 0.01 else "baseline better" if delta < -0.01 else "no material difference"
    return {
        "baseline_accuracy": base.accuracy, "candidate_accuracy": candidate.accuracy,
        "delta": None if base.accuracy is None or candidate.accuracy is None else round(candidate.accuracy - base.accuracy, 4),
        "baseline_samples": base.evaluated, "candidate_samples": candidate.evaluated,
        "verdict": verdict,
    }
