"""Uploading to TikTok by hand: its API only posts privately until an app passes an audit."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PLATFORM = "tiktok"
UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload"
CAPTION_MAX = 2200  # TikTok's caption limit
EXTRA_TAGS = ["#TechTok"]  # TikTok's own tech community tag, where AI-tool videos get found
_URL = re.compile(r"(?:https?://|www\.)\S+")  # links; plain brand names like kyde.com stay as text


def tiktok_caption(caption: str, hashtags: list[str], link_in_bio: bool, disclosure: str = "") -> str:
    """Links do not work in TikTok captions, so they are left out."""
    body = re.sub(r"\s{2,}", " ", _URL.sub("", caption)).strip()
    tail = "\n\n".join(
        part
        for part in (
            "Link in bio." if link_in_bio else "",
            disclosure,
            " ".join(dict.fromkeys(hashtags + EXTRA_TAGS)),
        )
        if part
    )
    room = CAPTION_MAX - len(tail) - 2
    if len(body) > room:
        body = body[: max(0, room - 1)].rstrip() + "…"
    return f"{body}\n\n{tail}"


def reveal_in_folder(path: Path) -> None:
    """Open the file's folder with the file selected. The path comes from the database, never from a request."""
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')  # explorer needs the quotes after the comma
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
