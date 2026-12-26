"""`reels-bot doctor`: check the setup and print a fix for each problem (section 8.3, section 9)."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from reels_bot.config import ConfigError, Settings, load_settings
from reels_bot.ops.proc import NO_WINDOW
from reels_bot.ops.tokens import TokenStore, days_left

WINDOWS_ESPEAK = Path(r"C:\Program Files\eSpeak NG\espeak-ng.exe")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""
    required: bool = True


def _version(cmd: list[str]) -> str | None:
    exe = shutil.which(cmd[0])
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, *cmd[1:]], capture_output=True, text=True, timeout=20, check=False, creationflags=NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""


def check_tools() -> list[Check]:
    checks = [
        Check(
            "Python 3.11 or 3.12",
            (3, 11) <= sys.version_info < (3, 13),
            sys.version.split()[0],
            "Kokoro TTS needs Python 3.11 or 3.12: winget install Python.Python.3.12, then rebuild .venv.",
        )
    ]
    node = _version(["node", "--version"])
    major = int(re.sub(r"[^\d].*", "", node.lstrip("v")) or 0) if node else 0
    checks.append(
        Check("Node 20+", major >= 20, node or "not found", "Install Node.js 20 LTS or newer from nodejs.org.")
    )
    for tool in ("ffmpeg", "ffprobe"):
        v = _version([tool, "-version"])
        checks.append(
            Check(
                tool,
                v is not None,
                (v or "not found")[:60],
                "Install FFmpeg (winget install Gyan.FFmpeg) and add its bin folder to PATH.",
            )
        )
    espeak = shutil.which("espeak-ng") or (str(WINDOWS_ESPEAK) if WINDOWS_ESPEAK.exists() else None)
    checks.append(
        Check(
            "espeak-ng",
            espeak is not None,
            espeak or "not found",
            "Install espeak-ng from github.com/espeak-ng/espeak-ng/releases (.msi) for Kokoro.",
        )
    )
    return checks


def check_packages() -> list[Check]:
    wanted = {
        "google.genai": "gemini",
        "googleapiclient": "youtube",
        "google_auth_oauthlib": "youtube",
        "playwright": "record",
        "kokoro": "voice",
        "soundfile": "voice",
        "faster_whisper": "captions",
    }
    out = []
    for module, extra in wanted.items():
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        out.append(Check(f"python package {module}", found, "", f'pip install -e ".[{extra}]"'))
    return out


def check_playwright() -> Check:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            path = Path(pw.chromium.executable_path)
        return Check("Playwright Chromium", path.exists(), str(path), "python -m playwright install chromium")
    except Exception as exc:
        return Check("Playwright Chromium", False, type(exc).__name__, "python -m playwright install chromium")


def check_remotion(root: Path) -> Check:
    ok = (root / "remotion" / "node_modules" / "remotion").exists()
    return Check("Remotion packages", ok, "", "cd remotion; npm install")


def check_settings(settings: Settings) -> list[Check]:
    s, cfg, paths = settings.secrets, settings.config, settings.paths
    out = [
        Check(
            "GEMINI_API_KEY",
            bool(s.gemini_api_key),
            "",
            "Create a key in Google AI Studio (no billing) and put it in .env.",
        ),
        Check(
            "Stock video key (PIXABAY_API_KEY or PEXELS_API_KEY)",
            bool(s.pixabay_api_key or s.pexels_api_key),
            ", ".join(n for n, k in (("Pixabay", s.pixabay_api_key), ("Pexels", s.pexels_api_key)) if k),
            "Sign up free at pixabay.com, copy the key shown on pixabay.com/api/docs/ and set PIXABAY_API_KEY in .env.",
        ),
        Check(
            "PRODUCT_HUNT_TOKEN",
            bool(s.product_hunt_token),
            "",
            "Create a developer token at producthunt.com/v2/oauth/applications.",
            required="producthunt" in cfg.ideas.sources,
        ),
        Check(
            "GITHUB_TOKEN (optional)",
            bool(s.github_token),
            "",
            "Optional: a fine-grained token with no scopes raises limits.",
            required=False,
        ),
    ]
    store = TokenStore(paths.tokens)
    if cfg.platforms.youtube.enabled:
        secret = Path(s.youtube_client_secret_path) if s.youtube_client_secret_path else None
        out.append(
            Check(
                "YouTube OAuth client JSON",
                bool(secret and secret.exists()),
                str(secret or ""),
                "Download the Desktop-app OAuth client JSON and set YOUTUBE_CLIENT_SECRET_PATH in .env.",
            )
        )
        out.append(Check("YouTube sign-in", store.exists("youtube"), "", "Run: reels-bot auth youtube"))
    if cfg.platforms.instagram.enabled:
        ig = store.load("instagram") or {}
        left = days_left(ig.get("expires_at"))
        out.append(
            Check(
                "Instagram sign-in",
                bool(ig),
                f"{left:.0f} days left" if left is not None else "",
                "Run: reels-bot auth instagram",
            )
        )
        out.append(
            Check(
                "Supabase fallback",
                bool(s.supabase_url and s.supabase_key),
                "",
                "Set SUPABASE_URL and SUPABASE_KEY (free tier) so Instagram can fetch the video.",
                required=False,
            )
        )
    if cfg.platforms.facebook.enabled:
        out.append(
            Check(
                "Facebook page_id",
                bool(cfg.platforms.facebook.page_id),
                "",
                "Set platforms.facebook.page_id in config.yaml.",
            )
        )
        out.append(Check("Facebook sign-in", store.exists("facebook"), "", "Run: reels-bot auth facebook"))
    if cfg.alerts.channel == "telegram":
        out.append(
            Check(
                "Telegram alerts",
                bool(s.telegram_bot_token and s.telegram_chat_id),
                "",
                "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env.",
            )
        )
    if cfg.alerts.channel == "email":
        out.append(
            Check(
                "Email alerts",
                bool(s.smtp_user and s.smtp_app_password),
                "",
                "Set SMTP_USER and SMTP_APP_PASSWORD (a Gmail app password) in .env.",
            )
        )
    tracks = [p for p in paths.music.glob("*") if p.suffix.lower() in {".mp3", ".wav", ".m4a", ".ogg", ".aac"}]
    out.append(
        Check(
            "Music tracks (6 or more)",
            len(tracks) >= 6,
            f"{len(tracks)} found",
            "Run `reels-bot add-music`, or put 'no attribution required' YouTube Audio Library tracks there.",
        )
    )
    out.append(
        Check(
            "dry_run",
            True,
            "on (nothing is published)" if cfg.dry_run else "off (live posting)",
            required=False,
        )
    )
    return out


def check_gemini_models(settings: Settings) -> Check:
    try:
        from reels_bot.gemini import GeminiClient

        client = GeminiClient(settings.secrets.gemini_api_key, None, 10)
        available = set(client.list_models())
    except Exception as exc:
        return Check("Gemini models", False, type(exc).__name__, "Check GEMINI_API_KEY and your network.")
    g = settings.config.gemini
    missing = [m for m in (g.text_model, g.judge_model, g.embed_model) if m not in available]
    return Check(
        "Gemini models",
        not missing,
        f"missing: {', '.join(missing)}" if missing else "all found",
        "Pick current free-tier model IDs from AI Studio and set them in config.yaml (gemini.*).",
    )


def run_doctor(root: Path, online: bool = False) -> list[Check]:
    results = check_tools() + check_packages() + [check_playwright(), check_remotion(root)]
    try:
        settings = load_settings(root)
    except ConfigError as exc:
        return [*results, Check("config.yaml / .env", False, str(exc), "Fix the keys named above.")]
    results.append(Check("config.yaml / .env", True, "valid"))
    results += check_settings(settings)
    if online and settings.secrets.gemini_api_key:
        results.append(check_gemini_models(settings))
    return results
