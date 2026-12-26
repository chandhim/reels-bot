"""Finds the documentation or source code a product's own page links to, so a link is never made up."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlparse

from reels_bot.domains import site_label, site_of
from reels_bot.interfaces import PageSnapshot

DOCUMENTATION = "documentation"
SOURCE_CODE = "source code"
_DOC_TEXT = re.compile(
    r"\b(docs|documentation|getting started|quick ?start|(?:user|developer) guide|api reference|help cent(?:er|re))\b",
    re.I,
)
_DOC_PATH = re.compile(r"/(docs|documentation|getting-started|quickstart|guide|guides|help|api-reference)(/|$)", re.I)
_DOC_HOSTS = (".readthedocs.io", ".gitbook.io", ".mintlify.app")
_FILE = re.compile(r"\.(pdf|zip|exe|dmg|deb|msi|gz|png|jpe?g|svg|mp4)$", re.I)
_SAFE_URL = re.compile(r"https?://[^\s<>\"]+$", re.I)  # it is written into the public description
MAX_URL_CHARS = 200
MIN_NAME = 4  # shorter repository names match too many sites by chance
_NOT_REPOSITORIES = {"features", "sponsors", "orgs", "topics", "marketplace", "login", "about"}


@dataclass(frozen=True)
class HelpLink:
    label: str
    url: str


class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.found.append((self._href, " ".join(" ".join(self._text).split())))
            self._href = None


def anchors(html: str) -> list[tuple[str, str]]:
    """The address and the text of every link on the page."""
    parser = _Anchors()
    parser.feed(html)
    return parser.found


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _same_name(label: str, other: str) -> bool:
    """One name contains the other; short names must be equal, since "go" is also in "django"."""
    if min(len(label), len(other)) < MIN_NAME:
        return label == other
    return label in other or other in label


def _repository(path: str, page_host: str) -> str | None:
    """The project's own repository, whatever file in it the page links to; pages also link to other projects."""
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2 or parts[0].lower() in _NOT_REPOSITORIES:
        return None
    label = _plain(site_label(page_host))
    owner, name = (_plain(p) for p in parts[:2])
    if not any(_same_name(label, part) for part in (owner, name)):
        return None
    return f"https://github.com/{parts[0]}/{parts[1]}"


def _classify(url: str, text: str, page_host: str) -> tuple[int, HelpLink] | None:
    """The link and its rank (0 is best), or None when it is not help for this product."""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if host == "github.com":
        repository = _repository(parts.path, page_host)
        return (2, HelpLink(SOURCE_CODE, repository)) if repository else None
    on_docs_host = host.endswith(_DOC_HOSTS) and _same_name(_plain(site_label(page_host)), _plain(host.split(".")[0]))
    if site_of(host) != site_of(page_host) and not on_docs_host:
        return None
    if _FILE.search(parts.path):
        return None
    if host.startswith("docs.") or _DOC_PATH.search(parts.path):
        return 0, HelpLink(DOCUMENTATION, url)
    return (1, HelpLink(DOCUMENTATION, url)) if _DOC_TEXT.search(text) else None


def find_help_links(page: PageSnapshot) -> list[HelpLink]:
    """Documentation first, its front page before deeper pages, then source code; without repeats."""
    base = page.final_url or page.url
    here = urldefrag(base).url.rstrip("/")
    ranked: list[tuple[int, HelpLink]] = []
    for href, text in anchors(page.html):
        try:
            url = urldefrag(urljoin(base, href.strip())).url
            if not _SAFE_URL.match(url) or len(url) > MAX_URL_CHARS or url.rstrip("/") == here:
                continue
            found = _classify(url, text, urlparse(base).hostname or "")
        except ValueError:  # a malformed address on the page
            continue
        if found is not None:
            ranked.append(found)
    ranked.sort(key=lambda item: (item[0], len(item[1].url)))
    return list(dict.fromkeys(link for _, link in ranked))
