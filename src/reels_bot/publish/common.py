"""Shared publishing helpers: links, captions, descriptions (FR-PUB-YT-2, FR-STAT-4, NFR-7)."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from reels_bot.qa.checks import DISCLOSURE

SITE_NAMES = {"pexels": "Pexels", "pixabay": "Pixabay"}


def with_utm(url: str, video_id: int, platform: str = "shorts") -> str:
    """Give every link a unique utm_content=<video_id> (FR-STAT-4)."""
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.setdefault("utm_source", "reels-bot")
    query.setdefault("utm_medium", platform)
    query["utm_content"] = str(video_id)
    return urlunparse(parts._replace(query=urlencode(query)))


def build_caption(
    caption: str,
    hashtags: list[str],
    links: list[str],
    has_affiliate: bool,
    credits: list[tuple[str, str]],
) -> str:
    """Caption body used for every platform. Adds disclosure when there is an affiliate link (NFR-7)."""
    lines = [caption.strip()]
    for link in links:
        lines.append(f"🔗 {link}")
    if has_affiliate:
        lines.append(DISCLOSURE)
    lines.append(credit_line(credits))
    lines.append(" ".join(hashtags))
    return "\n\n".join(line for line in lines if line)


def credit_line(credits: list[tuple[str, str]]) -> str:
    """'Stock video: Jane (Pexels), Bob (Pixabay)' from (creator, site) pairs (FR-BRL-3)."""
    parts = [f"{creator} ({SITE_NAMES.get(site, site.title())})" for creator, site in credits if creator]
    return "Stock video: " + ", ".join(parts) if parts else ""


def mentions_video(text: str | None, video_id: int) -> bool:
    """True when a post's text carries this video's link (FR-STAT-4). 16 must not match 160."""
    return re.search(rf"utm_content={video_id}(?!\d)", text or "") is not None


def youtube_title(title: str) -> str:
    """Title plus #Shorts, inside YouTube's 100-character limit."""
    suffix = " #Shorts"
    return title[: 100 - len(suffix)].rstrip() + suffix
