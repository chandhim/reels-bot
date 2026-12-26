"""Change single values in config.yaml without losing its comments and layout."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from reels_bot.config import AppConfig, ConfigError, load_app_config
from reels_bot.formats import FORMATS

KNOWN_VOICES = (
    *("af_heart", "af_bella", "af_nicole", "af_sarah", "af_sky"),
    *("am_michael", "am_fenrir", "am_puck", "am_adam", "am_eric"),
)
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_VALUE = re.compile(r"""^(?P<value>(?:"[^"]*"|'[^']*'|\[[^\]]*\]|\{[^}]*\}|[^#])*?)(?P<comment>\s+\#.*)?$""")


@dataclass(frozen=True)
class Setting:
    path: str
    group: str
    label: str
    kind: str  # bool | int | float | text | choice | choices | words | times
    help: str = ""
    low: float | None = None
    high: float | None = None
    options: tuple[str, ...] = ()


SETTINGS: tuple[Setting, ...] = (
    Setting(
        "require_approval", "Posting", "Ask me before posting", "bool", "Queued videos wait until you approve them."
    ),
    Setting(
        "review_scripts", "Production", "Ask me before filming", "bool", "Each new script waits for your approval."
    ),
    Setting(
        "posts_per_day", "Posting", "Posts per day", "int", "2 a day starts after 14 days without a problem.", 1, 2
    ),
    Setting("slots", "Posting", "Posting times", "times", "24-hour times in the audience's time zone, like 08:30."),
    Setting("produce_at", "Posting", "Start making videos at", "text", "This PC's time, like 01:00."),
    Setting("platforms.youtube.enabled", "Posting", "Post to YouTube", "bool"),
    Setting("platforms.instagram.enabled", "Posting", "Post to Instagram", "bool"),
    Setting("platforms.facebook.enabled", "Posting", "Post to Facebook", "bool"),
    Setting("platforms.facebook.page_id", "Posting", "Facebook Page ID", "text"),
    Setting(
        "channel_hashtags", "Posting", "Hashtags on every video", "words", "Added after the tool and topic hashtags."
    ),
    Setting("brand.name", "Posting", "Channel name on videos", "text", "Shown on thumbnails and in every video."),
    Setting("link_in_bio_url", "Posting", "Link in bio", "text", "Added to every caption. Leave empty for none."),
    Setting("formats", "Production", "Video formats", "choices", options=tuple(FORMATS)),
    Setting(
        "voice.voices",
        "Production",
        "Voices",
        "choices",
        "Used in turn. A new voice downloads the first time it speaks.",
        options=KNOWN_VOICES,
    ),
    Setting("quality.min_duration_s", "Production", "Shortest video (seconds)", "int", "", 5, 60),
    Setting("quality.max_duration_s", "Production", "Longest video (seconds)", "int", "", 20, 90),
    Setting(
        "quality.gate_min_avg",
        "Quality review",
        "Average score needed",
        "float",
        "Lower lets more videos through.",
        1,
        10,
    ),
    Setting("quality.gate_min_single", "Quality review", "Lowest score allowed for one part", "float", "", 1, 10),
    Setting("quality.banned_words", "Quality review", "Banned words", "words", "Separate with commas."),
    Setting("ideas.sources", "Ideas", "Where to look", "choices", options=("hackernews", "producthunt", "github")),
    Setting("ideas.blocked_categories", "Ideas", "Blocked categories", "words", "Separate with commas."),
    Setting("ideas.blocklist_domains", "Ideas", "Blocked websites", "words", "Separate with commas."),
    Setting("ideas.domain_cooldown_days", "Ideas", "Days before showing a site again", "int", "", 0, 3650),
    Setting(
        "gemini.max_calls_per_day",
        "Safety",
        "Gemini calls per day",
        "int",
        "The bot's own limit. Google's free limits still apply.",
        1,
        5000,
    ),
    Setting("alerts.channel", "Safety", "Send alerts to", "choice", options=("none", "telegram", "email")),
    Setting("killswitch.max_consecutive_failures", "Safety", "Failed uploads before posting pauses", "int", "", 1, 20),
    Setting("killswitch.views_drop_pct", "Safety", "Drop in views that pauses posting (%)", "int", "", 10, 100),
)
_BY_PATH = {s.path: s for s in SETTINGS}


def read_settings(config: AppConfig) -> list[dict[str, Any]]:
    values = config.model_dump()
    out = []
    for setting in SETTINGS:
        value: Any = values
        for key in setting.path.split("."):
            value = value[key]
        item = asdict(setting) | {"value": value}
        if setting.kind == "choices":  # keep values that were typed into the file by hand
            item["options"] = [*setting.options, *(v for v in value if v not in setting.options)]
        out.append(item)
    return out


def _clean_text(setting: Setting, value: Any) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{setting.label}: must be text")
    text = value.strip()
    if any(c in text for c in "\"'[]{},\\\n\r") or " #" in text:
        raise ConfigError(f"{setting.label}: quotes, commas and brackets are not allowed")
    if setting.kind == "choice" and text not in setting.options:
        raise ConfigError(f"{setting.label}: choose one of {', '.join(setting.options)}")
    if setting.path == "produce_at" and not _TIME.match(text):
        raise ConfigError(f"{setting.label}: {text or 'empty'} is not a time like 01:00")
    if setting.path == "link_in_bio_url" and text and not text.startswith("https://"):
        raise ConfigError(f"{setting.label}: must start with https://")
    return text


def _clean(setting: Setting, value: Any) -> Any:
    if setting.kind == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{setting.label}: must be on or off")
        return value
    if setting.kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ConfigError(f"{setting.label}: must be a number")
        if setting.kind == "int" and value != int(value):
            raise ConfigError(f"{setting.label}: must be a whole number")
        if not (setting.low or 0) <= value <= (setting.high or value):
            raise ConfigError(f"{setting.label}: must be between {setting.low:g} and {setting.high:g}")
        return int(value) if value == int(value) else float(value)
    if setting.kind in ("text", "choice"):
        return _clean_text(setting, value)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{setting.label}: must be a list")
    items = list(dict.fromkeys(v.strip() for v in value if v.strip()))
    if any(any(c in v for c in "\"'[]{}\\\n\r") for v in items):
        raise ConfigError(f"{setting.label}: quotes and brackets are not allowed")
    unknown = [v for v in items if setting.kind == "times" and not _TIME.match(v)]
    if unknown:
        raise ConfigError(f"{setting.label}: {unknown[0]} is not a time like 08:30")
    if setting.kind in ("choices", "times") and not items:
        raise ConfigError(f"{setting.label}: choose at least one")
    return items


def _set_line(line: str, key_end: int, value: Any) -> str:
    body = line[key_end:]
    match = _VALUE.match(body)
    comment = (match["comment"] if match else None) or ""
    return f"{line[:key_end]} {json.dumps(value, ensure_ascii=False)}{comment}"


def _find(lines: list[str], key: str, start: int, end: int, *, indented: bool) -> tuple[int, int] | None:
    pattern = re.compile(("^" if not indented else r"^\s+") + re.escape(key) + r"\s*:")
    for i in range(start, end):
        match = pattern.match(lines[i])
        if match:
            return i, match.end()
    return None


def _section(lines: list[str], name: str) -> tuple[int, int] | None:
    found = _find(lines, name, 0, len(lines), indented=False)
    if found is None:
        return None
    start = found[0] + 1
    end = next((i for i in range(start, len(lines)) if re.match(r"^[^\s#]", lines[i])), len(lines))
    return start, end


def _edit(text: str, path: str, value: Any) -> str:
    lines = text.splitlines()
    *parents, key = path.split(".")
    if not parents:
        found = _find(lines, key, 0, len(lines), indented=False)
        if found:
            lines[found[0]] = _set_line(lines[found[0]], found[1], value)
        else:
            lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
        return "\n".join(lines) + "\n"
    section = _section(lines, parents[0])
    if section is None:
        nested: Any = {key: value}
        for parent in reversed(parents[1:]):
            nested = {parent: nested}
        lines += [f"{parents[0]}:", *(f"  {k}: {json.dumps(v)}" for k, v in nested.items())]
        return "\n".join(lines) + "\n"
    start, end = section
    if len(parents) == 1:
        found = _find(lines, key, start, end, indented=True)
        if found:
            lines[found[0]] = _set_line(lines[found[0]], found[1], value)
        else:
            lines.insert(start, f"  {key}: {json.dumps(value, ensure_ascii=False)}")
        return "\n".join(lines) + "\n"
    found = _find(lines, parents[1], start, end, indented=True)  # platforms: youtube: { enabled: true, ... }
    if found is None:
        lines.insert(start, f"  {parents[1]}: {{ {key}: {json.dumps(value)} }}")
    else:
        lines[found[0]] = re.sub(
            rf"(\b{re.escape(key)}\s*:\s*)[^,}}\s]+", lambda m: m[1] + json.dumps(value), lines[found[0]], count=1
        )
    return "\n".join(lines) + "\n"


def _expected(raw: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(raw)
    for path, value in changes.items():
        *parents, key = path.split(".")
        node = out
        for parent in parents:
            node = node.setdefault(parent, {})
        node[key] = value
    return out


def save_settings(path: Path, changes: dict[str, Any]) -> AppConfig:
    """Write the changes, or raise ConfigError and leave the file alone."""
    unknown = [p for p in changes if p not in _BY_PATH]
    if unknown:
        raise ConfigError(f"Unknown setting: {', '.join(unknown)}")
    clean = {p: _clean(_BY_PATH[p], v) for p, v in changes.items()}
    raw = path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    text = raw.replace("\r\n", "\n")
    wanted = _expected(yaml.safe_load(text) or {}, clean)
    for setting_path, value in clean.items():
        text = _edit(text, setting_path, value)
    try:
        edited = yaml.safe_load(text)
    except yaml.YAMLError:
        edited = None
    if edited != wanted:
        raise ConfigError("config.yaml has a layout Studio cannot change safely. Edit the file by hand.")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8", newline=newline)
    try:
        config = load_app_config(tmp)
        if config.quality.min_duration_s >= config.quality.max_duration_s:
            raise ConfigError("The shortest video must be shorter than the longest one.")
        if config.quality.gate_min_single > config.quality.gate_min_avg:
            raise ConfigError("The lowest score for one part cannot be higher than the average needed.")
    except ConfigError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(path)
    return config
