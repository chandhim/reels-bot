"""Hashtags that name the tool first and match what the video shows."""

from __future__ import annotations

from typing import Any

MAX_HASHTAGS = 5  # a few relevant tags; YouTube shows the first three above the title


def _tag_body(text: str) -> str:
    """Hashtags stop at the first space or punctuation mark, so keep letters and digits only."""
    return "".join(ch for ch in text if ch.isalnum())


SHORT_NAME_WORDS = 3
SHORT_NAME_CHARS = 24
_HOSTING_SUFFIXES = {"github.io", "vercel.app", "netlify.app", "pages.dev", "herokuapp.com", "web.app"}
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov"}


def _domain_label(domain: str) -> str:
    """The brand part of a domain: kyde.com -> kyde, app.example.co.uk -> example, cool.github.io -> cool."""
    parts = [p for p in domain.lower().split(".") if p and p != "www"]
    if len(parts) < 2:
        return parts[0] if parts else ""
    if len(parts) >= 3 and (".".join(parts[-2:]) in _HOSTING_SUFFIXES or parts[-2] in _SECOND_LEVEL):
        return parts[-3]
    return parts[-2]


def brand_name(name: str, domain: str) -> str:
    """Name to tag a tool by. Source titles are often headlines, so long names fall back to the site's name."""
    name = name.strip()
    if name and len(name.split()) <= SHORT_NAME_WORDS and len(name) <= SHORT_NAME_CHARS:
        return name
    label = _domain_label(domain)
    for word in "".join(ch if ch.isalnum() else " " for ch in name).split():
        if word.lower() == label:
            return word  # the headline spells the brand: keep its capitals
    return label[:1].upper() + label[1:]


def tool_hashtag(name: str) -> str:
    """'Technic dev' -> '#TechnicDev'; keeps inner capitals ('HeyTimer')."""
    words = "".join(ch if ch.isalnum() else " " for ch in name).split()
    return "#" + "".join(w[:1].upper() + w[1:] for w in words) if words else ""


def final_hashtags(script_tags: list[str], tool_names: list[str], channel_tags: list[str]) -> list[str]:
    """Tool names first (on-topic and searched), then the script's topic tags, then the channel's own tags.

    Duplicates that differ only in case are merged (tool and channel spellings win), #Shorts is dropped
    (the YouTube title carries it), and topic tags are trimmed first when over MAX_HASHTAGS.
    """
    channel = _unique([f"#{b}" for b in (_tag_body(t) for t in channel_tags) if b], set())
    tools = _unique([t for t in (tool_hashtag(n) for n in tool_names) if t], {t.lower() for t in channel})
    reserved = {t.lower() for t in tools + channel} | {"#shorts"}
    topics: list[str] = []
    for tag in script_tags:
        body = _tag_body(tag)
        if body and f"#{body}".lower() not in reserved:
            reserved.add(f"#{body}".lower())
            topics.append(f"#{body}")
    room = max(0, MAX_HASHTAGS - len(tools) - len(channel))
    return tools + topics[:room] + channel


def brands(tools: list[dict[str, Any]]) -> list[str]:
    return [brand_name(str(t["name"]), str(t.get("domain", ""))) for t in tools]


def _unique(tags: list[str], taken: set[str]) -> list[str]:
    """Drop tags already in taken or repeated, ignoring case; keeps order."""
    out: list[str] = []
    seen = set(taken)
    for tag in tags:
        if tag.lower() not in seen:
            seen.add(tag.lower())
            out.append(tag)
    return out
