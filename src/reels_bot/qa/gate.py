"""Score gate: Gemini judges the finished video (FR-GATE-1..4)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from reels_bot.interfaces import LLM
from reels_bot.script import prompts
from reels_bot.script.writer import Script

FRAME_COUNT = 6
CRITERIA = ("hook", "clarity", "usefulness", "visual")

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{c: {"type": "number"} for c in CRITERIA},
        "reasons": {"type": "object", "properties": {c: {"type": "string"} for c in CRITERIA}},
    },
    "required": [*CRITERIA, "reasons"],
}


@dataclass(frozen=True)
class GateResult:
    scores: dict[str, float]
    reasons: dict[str, str]
    passed: bool

    @property
    def average(self) -> float:
        return sum(self.scores.values()) / len(self.scores)

    def feedback(self) -> str:
        return "\n".join(f"- {c} scored {self.scores[c]:.0f}/10: {self.reasons.get(c, '')}" for c in CRITERIA)


def decide(scores: dict[str, float], min_avg: float, min_single: float) -> bool:
    """FR-GATE-2: average >= 7 and no single score below 5."""
    return sum(scores.values()) / len(scores) >= min_avg and min(scores.values()) >= min_single


def judge(
    llm: LLM, model: str, script: Script, caption: str, frames: list[bytes], min_avg: float, min_single: float
) -> GateResult:
    script_text = json.dumps(
        {"hook": script.hook, "points": [p.model_dump() for p in script.points], "cta": script.cta}, indent=1
    )
    prompt = prompts.render(
        "judge", title=script.title, caption=caption, script=script_text, frame_count=len(frames)
    )
    raw = llm.generate_json(model, prompt, JUDGE_SCHEMA, images=frames)
    scores: dict[str, float] = {}
    for c in CRITERIA:
        try:
            scores[c] = max(1.0, min(10.0, float(raw.get(c, 1))))
        except (TypeError, ValueError):
            scores[c] = 1.0
    reasons_raw = raw.get("reasons") or {}
    reasons = {c: str(reasons_raw.get(c, ""))[:300] for c in CRITERIA}
    return GateResult(scores, reasons, decide(scores, min_avg, min_single))
