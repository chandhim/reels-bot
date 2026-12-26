"""Script writing (FR-SCR-1..5)."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from reels_bot.formats import FORMATS
from reels_bot.interfaces import LLM, ToolTrial
from reels_bot.ops.log import log_event
from reels_bot.script import prompts

MAX_PAGE_CHARS = 8000
MIN_WORDS = 75
MIN_TOOL_WORDS = 16  # spoken while the input is typed and the result shown
MAX_WORDS = 130
MAX_THUMBNAIL_WORDS = 6
MAX_CLOSING_SHARE = 0.4  # the rest of the video shows the product; QA needs at least half
MAX_LISTED_NAME_WORDS = 3  # longer idea names are news headlines
MAX_RETRIES = 2  # FR-SCR-5: first try + 2 retries


class ScriptPoint(BaseModel):
    model_config = ConfigDict(extra="ignore")

    on_screen_text: str = Field(min_length=1)
    narration: str = Field(min_length=1)
    scroll_target: str = Field(min_length=2)
    tool_index: int = Field(default=0, ge=0, le=2)
    uses_tool: bool = False  # shows the product's tool being used, instead of a section of its homepage

    @field_validator("on_screen_text")
    @classmethod
    def _six_words(cls, value: str) -> str:
        if word_count(value) > 6:
            raise ValueError("on_screen_text must be at most 6 words")
        return value.strip()


class Product(BaseModel):
    """What the video introduces at the end: the product's real name and what it is."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=40)
    summary: str = Field(min_length=3, max_length=120)

    @field_validator("summary")
    @classmethod
    def _short(cls, value: str) -> str:
        if word_count(value) > 14:
            raise ValueError("summary must be at most 14 words")
        return value.strip().rstrip(".")

    def spoken(self) -> str:
        joiner = "," if self.summary.lower().startswith(("a ", "an ", "the ")) else ":"
        return f"{self.name}{joiner} {self.summary}."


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
    products: list[Product] = Field(default_factory=list, max_length=3)  # empty in scripts saved before it existed
    thumbnail_text: str = ""

    @field_validator("thumbnail_text")
    @classmethod
    def _thumbnail_words(cls, value: str) -> str:
        if word_count(value) > MAX_THUMBNAIL_WORDS:
            raise ValueError(f"thumbnail_text must be at most {MAX_THUMBNAIL_WORDS} words")
        return value.strip()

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
        """Narration segments in order: hook, 3 points, introduction with CTA (FR-VOI-1)."""
        closing = " ".join(part for part in (self.introduction(), self.cta) if part)
        return [self.hook, *(p.narration for p in self.points), closing]

    def introduction(self) -> str:
        """Names and describes each product, for the closing card."""
        leads = ("This is",) if len(self.products) == 1 else ("First,", "Then", "And")
        return " ".join(f"{lead} {p.spoken()}" for lead, p in zip(leads, self.products, strict=False))

    def claims(self) -> list[str]:
        """The spoken parts that say something about a product, for the fact check."""
        return [part for part in (self.hook, *(p.narration for p in self.points), self.introduction()) if part]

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
                    "uses_tool": {"type": "boolean"},
                },
                "required": ["on_screen_text", "narration", "scroll_target", "tool_index"],
            },
        },
        "cta": {"type": "string"},
        "caption": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5},
        "broll_queries": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
        "format": {"type": "string"},
        "products": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "summary": {"type": "string"}},
                "required": ["name", "summary"],
            },
        },
        "thumbnail_text": {"type": "string"},
    },
    "required": [
        *("title", "hook", "points", "cta", "caption", "hashtags", "broll_queries", "format"),
        *("products", "thumbnail_text"),
    ],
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
    trial: ToolTrial | None = None
    title: str = ""  # the browser tab's title, often the only place a product's name is written

    def facts(self) -> str:
        """Everything a script may claim."""
        title = f"Page title: {self.title}" if self.title else ""
        return "\n\n".join(part for part in (title, self.trial.facts() if self.trial else "", self.page_text) if part)

    def label(self) -> str:
        """How the prompt names the tool."""
        return f"{self.name} (page title: {self.title})" if self.title else self.name

    def has_name(self, product: str) -> bool:
        """Whether this is what the product calls itself. A listing's short name counts; its headline does not."""
        name = _letters(product)
        if not name:
            return False
        listed = len(self.name.split()) <= MAX_LISTED_NAME_WORDS and name == _letters(self.name)
        return listed or name in _letters(f"{self.page_text} {self.domain} {self.title}")


class ScriptRejected(RuntimeError):
    pass


def _with_known_tools(script: Script, tool_count: int) -> Script:
    """With a single tool every point is about it, even when the model numbers the points instead."""
    if tool_count != 1:
        return script
    return script.model_copy(update={"points": [p.model_copy(update={"tool_index": 0}) for p in script.points]})


def _without_false_use(script: Script, tools: list[ToolPage]) -> Script:
    """Only a tool that was really tried can be shown in use."""
    if any(t.trial for t in tools):
        return script
    return script.model_copy(update={"points": [p.model_copy(update={"uses_tool": False}) for p in script.points]})


def validate_script(script: Script, tools: list[ToolPage], banned: list[str], fmt: str) -> list[str]:
    """Rules the schema cannot express. Returns a list of problems (empty = valid)."""
    problems: list[str] = []
    words = word_count(script.narration_text())
    if not MIN_WORDS <= words <= MAX_WORDS:
        # Say how far off it is: models fix a length much more reliably given a number of words to change.
        fix = (
            f"cut at least {words - MAX_WORDS} words"
            if words > MAX_WORDS
            else f"add at least {MIN_WORDS - words} words"
        )
        problems.append(f"total narration is {words} words; it must be {MIN_WORDS}-{MAX_WORDS} (FR-SCR-3): {fix}")
    if script.format != fmt:
        problems.append(f"format must be {fmt!r}")
    for i, point in enumerate(script.points):
        if point.tool_index >= len(tools):
            problems.append(f"point {i + 1} tool_index {point.tool_index} is out of range")
            continue
        if normalise(point.scroll_target) not in normalise(tools[point.tool_index].page_text):
            problems.append(f"point {i + 1} scroll_target is not copied exactly from the page: {point.scroll_target!r}")
    if any(t.trial for t in tools) and sum(p.uses_tool for p in script.points) != 1:
        problems.append("uses_tool must be true for exactly 1 point, the one about trying the tool")
    if any(p.uses_tool and word_count(p.narration) < MIN_TOOL_WORDS for p in script.points):
        problems.append(f"the narration of the uses_tool point needs at least {MIN_TOOL_WORDS} words")
    places = [(p.tool_index, normalise(p.scroll_target)) for p in script.points]
    if len(set(places)) < len(places):
        problems.append("each point needs its own scroll_target, from a different section of the page")
    all_text = " ".join(
        [
            *(script.title, script.caption, script.narration_text(), script.thumbnail_text),
            *(p.on_screen_text for p in script.points),
        ]
    )
    hits = find_banned(all_text, banned)
    if hits:
        problems.append(f"banned words used: {', '.join(hits)}")
    return problems


def _letters(text: str) -> str:
    return re.sub(r"[\W_]", "", text.lower())


def product_problems(script: Script, tools: list[ToolPage]) -> list[str]:
    """The introduction must name every tool, by a name its own page or address uses."""
    if len(script.products) != len(tools):
        return [f"products must have exactly {len(tools)} entries, one per tool, in tool order"]
    problems = []
    closing = word_count(script.segments()[-1])
    if closing > MAX_CLOSING_SHARE * word_count(script.narration_text()):
        problems.append(f"the product introductions and cta are {closing} words, too long; shorten each summary")
    for product, tool in zip(script.products, tools, strict=True):
        if not tool.has_name(product.name):
            problems.append(f"product name {product.name!r} is not on the page; use the name the page itself uses")
    return problems


def _without_long_cover(raw: dict[str, Any]) -> dict[str, Any]:
    """Cover words that are too long are left out (the hook is used), not worth another script."""
    text = raw.get("thumbnail_text")
    return {**raw, "thumbnail_text": ""} if not isinstance(text, str) or word_count(text) > MAX_THUMBNAIL_WORDS else raw


def page_text_for_prompt(tools: list[ToolPage]) -> str:
    if len(tools) == 1:
        return tools[0].page_text[:MAX_PAGE_CHARS]
    share = MAX_PAGE_CHARS // len(tools)
    return "\n\n".join(
        f"=== TOOL {i} (tool_index {i}): {t.label()} - {t.url} ===\n{t.page_text[:share]}" for i, t in enumerate(tools)
    )


def _tool_use(tools: list[ToolPage]) -> str:
    trial = next((t.trial for t in tools if t.trial), None)
    if trial is None:
        return 'Set "uses_tool" to false for every point.'
    return (
        "We tried the product's own tool, and viewers will see it being used. These facts count as PAGE TEXT too:\n"
        f'"""\n{trial.facts()}\n"""\n'
        'Set "uses_tool" to true for exactly 1 point and make it about this: say what is entered, then the most '
        "interesting result, with its number exactly as shown, and what it tells the viewer. Pick the point where it "
        "fits best, preferably the first. Its scroll_target must still be a phrase from the homepage's PAGE TEXT. "
        f"Its narration needs at least {MIN_TOOL_WORDS} words. "
        "The hook may promise this result. The other two points are about sections of the homepage."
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
        tool_names = ", ".join(f"{i}: {t.label()}" for i, t in enumerate(tools))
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
            tool_use=_tool_use(tools),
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
            if attempt == MAX_RETRIES and any("uses_tool" in p for p in problems):
                tools = [replace(t, trial=None) for t in tools]  # a video without the tool beats none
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
                script = _with_known_tools(Script.model_validate(_without_long_cover(raw)), len(tools))
                script = _without_false_use(script, tools)
                problems = validate_script(script, tools, self.banned, fmt) + product_problems(script, tools)
            except ValidationError as exc:
                problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
            if not problems:
                return script
            log_event("script_invalid", attempt=attempt + 1, problems=problems)
        raise ScriptRejected("script failed validation 3 times: " + "; ".join(problems))
