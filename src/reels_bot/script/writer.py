"""Script writing (FR-SCR-1..5)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from reels_bot.formats import FORMATS
from reels_bot.interfaces import LLM
from reels_bot.ops.log import log_event
from reels_bot.script import prompts

MAX_PAGE_CHARS = 8000
MIN_WORDS = 75
MAX_WORDS = 110
MAX_RETRIES = 2  # FR-SCR-5: first try + 2 retries


class ScriptPoint(BaseModel):
    model_config = ConfigDict(extra="ignore")

    on_screen_text: str = Field(min_length=1)
    narration: str = Field(min_length=1)
    scroll_target: str = Field(min_length=2)
    tool_index: int = Field(default=0, ge=0, le=2)

    @field_validator("on_screen_text")
    @classmethod
    def _six_words(cls, value: str) -> str:
        if word_count(value) > 6:
            raise ValueError("on_screen_text must be at most 6 words")
        return value.strip()


class Script(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=3, max_length=70)
    hook: str = Field(min_length=1)
    points: list[ScriptPoint] = Field(min_length=3, max_length=3)
    cta: str = Field(min_length=1)
    caption: str = Field(min_length=1, max_length=300)
    hashtags: list[str] = Field(min_length=3, max_length=5)
    broll_queries: list[str] = Field(min_length=2, max_length=2)
    format: str

    @field_validator("hook")
    @classmethod
    def _hook_words(cls, value: str) -> str:
        if word_count(value) > 12:
            raise ValueError("hook must be at most 12 words")
        return value.strip()

    @field_validator("hashtags")
    @classmethod
    def _hashtags(cls, value: list[str]) -> list[str]:
        return [tag if tag.startswith("#") else f"#{tag}" for tag in (t.strip().replace(" ", "") for t in value)]

    @field_validator("format")
    @classmethod
    def _format(cls, value: str) -> str:
        if value not in FORMATS:
            raise ValueError(f"unknown format {value!r}")
        return value

    def segments(self) -> list[str]:
        """Narration segments in order: hook, 3 points, CTA (FR-VOI-1)."""
        return [self.hook, *(p.narration for p in self.points), self.cta]

    def narration_text(self) -> str:
        return " ".join(self.segments())

    def embedding_text(self) -> str:
        """Text used for duplicate detection (FR-DUP-1)."""
        return " ".join([self.title, self.hook, *(f"{p.on_screen_text}. {p.narration}" for p in self.points)])


SCRIPT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "hook": {"type": "string"},
        "points": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "on_screen_text": {"type": "string"},
                    "narration": {"type": "string"},
                    "scroll_target": {"type": "string"},
                    "tool_index": {"type": "integer"},
                },
                "required": ["on_screen_text", "narration", "scroll_target", "tool_index"],
            },
        },
        "cta": {"type": "string"},
        "caption": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5},
        "broll_queries": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
        "format": {"type": "string"},
    },
    "required": ["title", "hook", "points", "cta", "caption", "hashtags", "broll_queries", "format"],
}


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-\.]*", text))


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def find_banned(text: str, banned: list[str]) -> list[str]:
    lowered = normalise(text)
    return [w for w in banned if re.search(rf"(?<![a-z]){re.escape(w.lower())}(?![a-z])", lowered)]


@dataclass(frozen=True)
class ToolPage:
    idea_id: int
    name: str
    url: str
    domain: str
    page_text: str


class ScriptRejected(RuntimeError):
    pass


def _with_known_tools(script: Script, tool_count: int) -> Script:
    """With a single tool every point is about it, even when the model numbers the points instead."""
    if tool_count != 1:
        return script
    return script.model_copy(update={"points": [p.model_copy(update={"tool_index": 0}) for p in script.points]})


def validate_script(script: Script, tools: list[ToolPage], banned: list[str], fmt: str) -> list[str]:
    """Rules the schema cannot express. Returns a list of problems (empty = valid)."""
    problems: list[str] = []
    words = word_count(script.narration_text())
    if not MIN_WORDS <= words <= MAX_WORDS:
        problems.append(f"total narration is {words} words; it must be {MIN_WORDS}-{MAX_WORDS} (FR-SCR-3)")
    if script.format != fmt:
        problems.append(f"format must be {fmt!r}")
    for i, point in enumerate(script.points):
        if point.tool_index >= len(tools):
            problems.append(f"point {i + 1} tool_index {point.tool_index} is out of range")
            continue
        if normalise(point.scroll_target) not in normalise(tools[point.tool_index].page_text):
            problems.append(f"point {i + 1} scroll_target is not copied exactly from the page: {point.scroll_target!r}")
    places = [(p.tool_index, normalise(p.scroll_target)) for p in script.points]
    if len(set(places)) < len(places):
        problems.append("each point needs its own scroll_target, from a different section of the page")
    all_text = " ".join(
        [script.title, script.caption, script.narration_text(), *(p.on_screen_text for p in script.points)]
    )
    hits = find_banned(all_text, banned)
    if hits:
        problems.append(f"banned words used: {', '.join(hits)}")
    return problems


def page_text_for_prompt(tools: list[ToolPage]) -> str:
    if len(tools) == 1:
        return tools[0].page_text[:MAX_PAGE_CHARS]
    share = MAX_PAGE_CHARS // len(tools)
    return "\n\n".join(
        f"=== TOOL {i} (tool_index {i}): {t.name} - {t.url} ===\n{t.page_text[:share]}" for i, t in enumerate(tools)
    )


class ScriptWriter:
    def __init__(self, llm: LLM, model: str, banned_words: list[str]) -> None:
        self.llm = llm
        self.model = model
        self.banned = banned_words

    def build_prompt(
        self,
        tools: list[ToolPage],
        fmt: str,
        *,
        examples: list[str] | None = None,
        feedback: str | None = None,
        has_affiliate: bool = False,
        problems: list[str] | None = None,
    ) -> str:
        examples_block = ""
        if examples:
            joined = "\n".join(f"- {e}" for e in examples)
            examples_block = (
                f"\nHooks and titles from our best videos (match their style, not their words):\n{joined}\n"
            )
        feedback_block = ""
        if feedback:
            feedback_block += f"\nA reviewer rejected the last version. Fix these problems:\n{feedback}\n"
        if problems:
            feedback_block += "\nYour previous answer was invalid:\n" + "\n".join(f"- {p}" for p in problems) + "\n"
        tool_names = ", ".join(f"{i}: {t.name}" for i, t in enumerate(tools))
        fmt_info = FORMATS[fmt]
        cta_extra = " Mention that the link is in the description." if has_affiliate else ""
        return prompts.render(
            "script",
            name=tool_names,
            url=", ".join(t.url for t in tools),
            format=fmt,
            format_description=fmt_info.description,
            page_text=page_text_for_prompt(tools),
            banned_words=", ".join(self.banned) or "(none)",
            cta_extra=cta_extra,
            caption_extra="",
            examples=examples_block,
            feedback=feedback_block,
        )

    def write(
        self,
        tools: list[ToolPage],
        fmt: str,
        *,
        examples: list[str] | None = None,
        feedback: str | None = None,
        has_affiliate: bool = False,
    ) -> Script:
        """FR-SCR-2..5: call the LLM with structured output; retry up to 2 times; then raise ScriptRejected."""
        problems: list[str] = []
        for attempt in range(MAX_RETRIES + 1):
            prompt = self.build_prompt(
                tools,
                fmt,
                examples=examples,
                feedback=feedback,
                has_affiliate=has_affiliate,
                problems=problems,
            )
            raw = self.llm.generate_json(self.model, prompt, SCRIPT_JSON_SCHEMA)
            try:
                script = _with_known_tools(Script.model_validate(raw), len(tools))
                problems = validate_script(script, tools, self.banned, fmt)
            except ValidationError as exc:
                problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
            if not problems:
                return script
            log_event("script_invalid", attempt=attempt + 1, problems=problems)
        raise ScriptRejected("script failed validation 3 times: " + "; ".join(problems))
