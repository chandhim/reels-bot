"""Shared publishing helpers: links, captions, descriptions (FR-PUB-YT-2, FR-STAT-4, NFR-7)."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from reels_bot.qa.checks import DISCLOSURE

PEXELS_CREDIT = "Stock video: Pexels"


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
    credits: list[str],
) -> str:
    """Caption body used for every platform. Adds disclosure when there is an affiliate link (NFR-7)."""
    lines = [caption.strip()]
    for link in links:
        lines.append(f"🔗 {link}")
    if has_affiliate:
        lines.append(DISCLOSURE)
    if credits:
        lines.append(PEXELS_CREDIT + " (" + ", ".join(credits) + ")")
    lines.append(" ".join(hashtags))
    return "\n\n".join(line for line in lines if line)


def youtube_title(title: str) -> str:
    """Title plus #Shorts, inside YouTube's 100-character limit."""
    suffix = " #Shorts"
    return title[: 100 - len(suffix)].rstrip() + suffix
