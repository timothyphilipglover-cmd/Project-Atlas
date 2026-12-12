"""Research decision states (hypothetical display labels only).

STRONG_BUY / STRONG_SELL require a VALIDATED research gate. A gate's thresholds
come only from a recorded, approved promotion (evaluation.registry); nothing here
invents a number. Without a validated gate the result is NO_ACTION, or HOLD if a
simulated position already exists. Incomplete, stale, contradictory or abstaining
inputs always give NO_ACTION.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Prediction

STATES = ("STRONG_BUY", "STRONG_SELL", "HOLD", "NO_ACTION")
DISPLAY = {
    "STRONG_BUY": "Strong buy (hypothetical research label)",
    "STRONG_SELL": "Strong sell (hypothetical research label)",
    "HOLD": "Hold simulated position",
    "NO_ACTION": "No action — insufficient or unvalidated evidence",
}


@dataclass(frozen=True)
class Gate:
    validated: bool
    min_probability: float | None = None
    min_supporting_groups: int | None = None
    source: str = "no validated gate"

    @classmethod
    def closed(cls) -> "Gate":
        return cls(False)


@dataclass(frozen=True)
class Decision:
    state: str
    reason: str
    strong_sell_kind: str | None = None


def decide(
    prediction: Prediction,
    supporting: int,
    opposing: int,
    quality_ok: bool,
    quality_reason: str,
    gate: Gate,
    has_position: bool,
) -> Decision:
    hold_or_none = "HOLD" if has_position else "NO_ACTION"
    if not quality_ok:
        return Decision("NO_ACTION", f"data quality: {quality_reason}")
    if prediction.direction == "abstain":
        return Decision("NO_ACTION", f"model abstained: {prediction.note}")
    if not gate.validated:
        why = "research gate not validated; strong states disabled"
        if has_position:
            return Decision("HOLD", f"existing simulated position; {why}")
        return Decision("NO_ACTION", why)
    if supporting > 0 and opposing > 0 and opposing >= supporting:
        return Decision(hold_or_none, "contradictory evidence groups")
    if prediction.direction not in ("up", "down"):
        return Decision(hold_or_none, "neutral prediction")
    if prediction.probability_status != "calibrated" or prediction.probability_up is None:
        return Decision(hold_or_none, "probability not calibrated")
    p = prediction.probability_up if prediction.direction == "up" else 1 - prediction.probability_up
    if p < gate.min_probability or supporting < gate.min_supporting_groups:
        return Decision(hold_or_none, f"below validated gate ({gate.source})")
    if prediction.direction == "up":
        if has_position:
            return Decision("HOLD", "bullish view on existing simulated position")
        return Decision("STRONG_BUY", f"passes validated gate ({gate.source})")
    kind = "exit_simulated_position" if has_position else "bearish_view"
    return Decision("STRONG_SELL", f"passes validated gate ({gate.source})", kind)
