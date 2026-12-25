"""Fact check narration against the saved page text (FR-FACT-1, FR-FACT-2)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from reels_bot.interfaces import LLM
from reels_bot.script import prompts

MAX_PAGE_CHARS = 30_000  # three tools' pages at full length: a shorter cut calls true claims unsupported

FACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "sentence": {"type": "string"},
                    "supported": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["index", "supported"],
            },
        }
    },
    "required": ["results"],
}


@dataclass(frozen=True)
class FactResult:
    sentence: str
    supported: bool
    reason: str = ""


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def check_facts(llm: LLM, model: str, page_text: str, sentences: list[str]) -> list[FactResult]:
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(sentences))
    prompt = prompts.render("factcheck", page_text=page_text[:MAX_PAGE_CHARS], sentences=numbered)
    raw = llm.generate_json(model, prompt, FACT_SCHEMA)
    by_index = {int(r.get("index", -1)): r for r in (raw.get("results") or []) if isinstance(r, dict)}
    results = []
    for i, sentence in enumerate(sentences):
        row = by_index.get(i)
        # A sentence the checker skipped counts as unsupported: safer for monetization.
        supported = bool(row.get("supported")) if row else False
        results.append(FactResult(sentence, supported, str(row.get("reason", "")) if row else "not checked"))
    return results


def unsupported(results: list[FactResult]) -> list[FactResult]:
    return [r for r in results if not r.supported]
