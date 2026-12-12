"""Structured research evidence shared by all independent modules.

External text (news, model output, trader notes) is DATA. It is sanitised,
length-capped, flagged when it looks like an instruction, and never executed or
followed. Validation rejects anything that does not match the schema.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from ..clock import utc_iso

MODULES = ("technical", "quantitative", "market_context", "news_event", "trader_pattern")
STATUSES = ("ok", "insufficient", "unavailable", "inactive")
DIRECTIONS = ("bullish", "bearish", "neutral", "unknown")
MAX_TEXT = 2000

_INJECTION = re.compile(
    r"(?i)(ignore (all )?(previous|prior|above)|disregard .{0,20}instructions|system prompt"
    r"|you are now|new instructions|execute|run the following|rm -rf|curl |api[_-]?key"
    r"|send .{0,20}(to|http)|http://|https://)")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitise(text: object, limit: int = MAX_TEXT) -> tuple[str, bool]:
    """Return (clean_text, looked_like_instruction). Never raises on bad input."""
    s = "" if text is None else str(text)
    s = _CONTROL.sub(" ", s).strip()
    flagged = bool(_INJECTION.search(s))
    if len(s) > limit:
        s, flagged = s[:limit] + "…", True
    return s, flagged


@dataclass
class Evidence:
    module: str
    asset_id: str
    as_of: datetime
    horizon: int | None
    status: str
    direction: str = "unknown"
    evidence: list = field(default_factory=list)
    counter_evidence: list = field(default_factory=list)
    uncertainty: str = "not quantified"
    provenance: dict = field(default_factory=dict)
    untrusted: bool = False
    untrusted_flags: list = field(default_factory=list)
    note: str = ""

    def __post_init__(self):
        if self.module not in MODULES:
            raise ValueError(f"unknown module {self.module!r}")
        if self.status not in STATUSES:
            raise ValueError(f"unknown status {self.status!r}")
        if self.direction not in DIRECTIONS:
            raise ValueError(f"unknown direction {self.direction!r}")

    def clean_evidence(self) -> str:
        """Single provenance-carrying string for display; flags external text."""
        parts = [f"{self.module}: {self.status}"]
        parts += [f"+ {sanitise(e)[0]}" for e in self.evidence]
        parts += [f"- {sanitise(c)[0]}" for c in self.counter_evidence]
        return " | ".join(parts)

    def to_payload(self) -> dict:
        return {
            "module": self.module, "asset_id": self.asset_id, "as_of": utc_iso(self.as_of),
            "horizon": self.horizon, "status": self.status, "direction": self.direction,
            "evidence": [sanitise(e)[0] for e in self.evidence],
            "counter_evidence": [sanitise(c)[0] for c in self.counter_evidence],
            "uncertainty": self.uncertainty,
            "provenance": {k: sanitise(v, 200)[0] for k, v in self.provenance.items()},
            "untrusted": self.untrusted,
            "untrusted_flags": self.untrusted_flags,
            "note": self.note,
        }


def validate_ai_output(payload: object) -> dict:
    """Strict schema for optional LLM output. Returns a validated dict or raises."""
    if not isinstance(payload, dict):
        raise ValueError("AI output must be a JSON object")
    allowed = {"direction", "evidence", "counter_evidence", "uncertainty", "confidence_note"}
    if set(payload) - allowed:
        raise ValueError(f"unexpected fields: {sorted(set(payload) - allowed)}")
    if payload.get("direction") not in DIRECTIONS:
        raise ValueError("direction must be bullish|bearish|neutral|unknown")
    for key in ("evidence", "counter_evidence"):
        v = payload.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v) or len(v) > 10:
            raise ValueError(f"{key} must be a list of at most 10 strings")
    return {
        "direction": payload["direction"],
        "evidence": [sanitise(x)[0] for x in payload.get("evidence", [])],
        "counter_evidence": [sanitise(x)[0] for x in payload.get("counter_evidence", [])],
        "uncertainty": sanitise(payload.get("uncertainty", "not quantified"), 300)[0],
        "confidence_note": sanitise(payload.get("confidence_note", ""), 300)[0],
        "untrusted": True,
    }
