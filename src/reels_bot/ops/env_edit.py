"""Read and change the keys in .env from Studio.

Secrets never leave the server in full: the page only sees whether a key is set and its last few characters.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

MAX_VALUE_LEN = 4096
PREVIEW_CHARS = 4
YOUTUBE_CLIENT_FILE = "youtube_client_secret.json"


@dataclass(frozen=True)
class EnvKey:
    name: str
    label: str
    group: str
    help: str = ""
    secret: bool = True


ENV_KEYS: tuple[EnvKey, ...] = (
    EnvKey(
        "GEMINI_API_KEY", "Gemini API key", "Needed", "Google AI Studio > Get API key. Use a project with no billing."
    ),
    EnvKey(
        "PIXABAY_API_KEY",
        "Pixabay API key",
        "Needed",
        "Free at pixabay.com: shown on pixabay.com/api/docs when signed in.",
    ),
    EnvKey(
        "PRODUCT_HUNT_TOKEN", "Product Hunt token", "Needed", "producthunt.com/v2/oauth/applications > Create Token."
    ),
    EnvKey("PEXELS_API_KEY", "Pexels API key", "Optional", "Optional second stock-video site."),
    EnvKey("GITHUB_TOKEN", "GitHub token", "Optional", "Optional: a token with no scopes raises search limits."),
    EnvKey("META_APP_ID", "Meta app ID", "Instagram and Facebook", secret=False),
    EnvKey("META_APP_SECRET", "Meta app secret", "Instagram and Facebook"),
    EnvKey("INSTAGRAM_APP_ID", "Instagram app ID", "Instagram and Facebook", secret=False),
    EnvKey("INSTAGRAM_APP_SECRET", "Instagram app secret", "Instagram and Facebook"),
    EnvKey(
        "META_REDIRECT_URI",
        "Meta redirect address",
        "Instagram and Facebook",
        "Usually https://localhost/",
        secret=False,
    ),
    EnvKey(
        "SUPABASE_URL",
        "Supabase project URL",
        "Instagram and Facebook",
        "Lets Instagram fetch the video.",
        secret=False,
    ),
    EnvKey("SUPABASE_KEY", "Supabase service key", "Instagram and Facebook"),
    EnvKey("TELEGRAM_BOT_TOKEN", "Telegram bot token", "Alerts"),
    EnvKey("TELEGRAM_CHAT_ID", "Telegram chat ID", "Alerts", secret=False),
    EnvKey("SMTP_USER", "Gmail address for alerts", "Alerts", secret=False),
    EnvKey("SMTP_APP_PASSWORD", "Gmail app password", "Alerts"),
    EnvKey("ALERT_EMAIL_TO", "Send alerts to", "Alerts", secret=False),
)
KNOWN_KEYS = {k.name for k in ENV_KEYS} | {"YOUTUBE_CLIENT_SECRET_PATH"}


class EnvError(ValueError):
    """A change the owner asked for that cannot be saved; the message says why."""


# ------------------------------------------------------------ .env
def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return {k: v or "" for k, v in dotenv_values(path).items()}


def _preview(key: EnvKey, value: str) -> str:
    if not value:
        return ""
    if not key.secret:
        return value
    return f"ends in {value[-PREVIEW_CHARS:]}" if len(value) > 2 * PREVIEW_CHARS else "set"


def env_summary(path: Path) -> list[dict[str, Any]]:
    values = read_env(path)
    return [
        {
            "name": k.name,
            "label": k.label,
            "group": k.group,
            "help": k.help,
            "secret": k.secret,
            "set": bool(values.get(k.name)),
            "preview": _preview(k, values.get(k.name, "")),
        }
        for k in ENV_KEYS
    ]


def _quote(value: str) -> str:
    if value and all(c.isalnum() or c in "-_.:/@+=~,%" for c in value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _validate_env_update(updates: dict[str, str]) -> None:
    for name, value in updates.items():
        if name not in KNOWN_KEYS:
            raise EnvError(f"{name} is not a reels-bot setting")
        if "${" in value:
            raise EnvError(f"{name} cannot contain ${{")
        if "\n" in value or "\r" in value or "\x00" in value:
            raise EnvError(f"{name} must be on one line")
        if len(value) > MAX_VALUE_LEN:
            raise EnvError(f"{name} is too long")


def write_env(path: Path, updates: dict[str, str]) -> None:
    """Set (or clear, with "") the given keys, keeping every other line and comment as it was."""
    _validate_env_update(updates)
    remaining = {k: v.strip() for k, v in updates.items()}
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out = []
    for line in lines:
        name = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and name in remaining:
            out.append(f"{name}={_quote(remaining.pop(name))}")
        else:
            out.append(line)
    out += [f"{name}={_quote(value)}" for name, value in remaining.items()]
    _replace_file(path, "\n".join(out) + "\n")


def save_youtube_client(root: Path, env_path: Path, content: str) -> Path:
    """Store the Google 'Desktop app' OAuth client JSON under data/ and point .env at it."""
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise EnvError("That file is not JSON. Download the OAuth client JSON from Google Cloud again.") from exc
    if not isinstance(data, dict) or "installed" not in data:
        raise EnvError('That is not a "Desktop app" OAuth client. Create one under Credentials > OAuth client ID.')
    target = root / "data" / "secrets" / YOUTUBE_CLIENT_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    _replace_file(target, json.dumps(data, indent=2))
    write_env(env_path, {"YOUTUBE_CLIENT_SECRET_PATH": str(target)})
    return target


def _replace_file(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
