"""Score gate: Gemini judges the finished video (FR-GATE-1..4)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from reels_bot.interfaces import LLM, Action
from reels_bot.script import prompts
from reels_bot.script.writer import Script

FRAME_COUNT = 24  # close enough together that the judge can tell movement from a slideshow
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


# Plain facts only: the log says what was done, never how good it is.
ACTION_FACTS = {
    "demo": "a video on the page plays",
    "tap": "the cursor clicks a control on the page",
    "picture": "the product's own picture is shown large while the view moves across it",
    "point": "the cursor points at a part of the text",
    "type": "a value is typed into an input on the product's site",
    "result": "the cursor points at what the page shows after that input",
}


def _action_log(actions: list[Action] | None) -> str:
    if actions is None:
        return "- no log was kept for this video"
    lines = [f"- {a.start_s:.1f}-{a.end_s:.1f} s: {ACTION_FACTS.get(a.kind, a.kind)}" for a in actions]
    return "\n".join(lines) or "- nothing besides scrolling"


def judge(
    llm: LLM,
    model: str,
    script: Script,
    caption: str,
    frames: list[bytes],
    min_avg: float,
    min_single: float,
    duration_s: float,
    actions: list[Action] | None,
) -> GateResult:
    script_text = json.dumps(
        {
            "hook": script.hook,
            "points": [p.model_dump() for p in script.points],
            "introduction": script.introduction(),
            "cta": script.cta,
        },
        indent=1,
    )
    times = ", ".join(f"{duration_s * (i + 0.5) / len(frames):.1f}" for i in range(len(frames)))
    prompt = prompts.render(
        "judge",
        title=script.title,
        caption=caption,
        script=script_text,
        frame_count=len(frames),
        frame_times=times,
        actions=_action_log(actions),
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
