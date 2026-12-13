"""Prompt templates live as .txt files in script/prompts/ (NFR-9). Placeholders look like {{name}}."""

from __future__ import annotations

import re
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def load(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.txt").read_text(encoding="utf-8")


def render(template_name: str, /, **values: object) -> str:
    template = load(template_name)
    missing = sorted({key for key in _PLACEHOLDER.findall(template) if key not in values})
    if missing:
        raise KeyError(f"prompt {template_name!r} is missing values for: {', '.join(missing)}")
    return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), template)
