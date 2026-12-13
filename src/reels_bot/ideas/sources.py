"""Idea sources (FR-IDEA-1): Hacker News Algolia, Product Hunt v2, GitHub search."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from reels_bot.http import HttpClient
from reels_bot.interfaces import Candidate

AI_WORDS = re.compile(
    r"\b(ai|llm|gpt|agent|agents|genai|chatbot|copilot|ml|machine learning|claude|gemini)\b", re.I
)


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def clean_show_hn_title(title: str) -> tuple[str, str]:
    """'Show HN: Foo – An AI thing' -> ('Foo', 'An AI thing')."""
    body = re.sub(r"^show hn:\s*", "", title, flags=re.I).strip()
    parts = re.split(r"\s+[–—\-:|]\s+", body, maxsplit=1)
    name = parts[0].strip()
    desc = parts[1].strip() if len(parts) > 1 else body
    return name[:200], desc


class HackerNewsSource:
    name = "hackernews"
    URL = "https://hn.algolia.com/api/v1/search"

    def __init__(self, http: HttpClient, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.http = http
        self.now = now

    def fetch(self) -> list[Candidate]:
        since = int((self.now() - timedelta(hours=48)).timestamp())
        params: dict[str, str | int] = {
            "query": "AI",
            "tags": "show_hn",
            "numericFilters": f"created_at_i>{since}",
            "hitsPerPage": 100,
        }
        data = self.http.get_json("hackernews", "search", self.URL, params=params)
        out: list[Candidate] = []
        for hit in data.get("hits", []):
            url = hit.get("url") or ""
            title = hit.get("title") or ""
            if not url or not AI_WORDS.search(title):
                continue
            name, desc = clean_show_hn_title(title)
            out.append(Candidate(name, url, desc, self.name, float(hit.get("points") or 0)))
        return out


PRODUCT_HUNT_QUERY = """
query TopAI($after: DateTime!) {
  posts(order: VOTES, topic: "artificial-intelligence", postedAfter: $after, first: 20) {
    edges { node { name tagline website url votesCount } }
  }
}
"""


class ProductHuntSource:
    name = "producthunt"
    URL = "https://api.producthunt.com/v2/api/graphql"

    def __init__(
        self, http: HttpClient, token: str, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self.http = http
        self.token = token
        self.now = now

    def fetch(self) -> list[Candidate]:
        if not self.token:
            raise RuntimeError("PRODUCT_HUNT_TOKEN is not set")
        after = (self.now() - timedelta(days=1)).isoformat()
        response = self.http.request(
            "producthunt",
            "graphql.posts",
            "POST",
            self.URL,
            json={"query": PRODUCT_HUNT_QUERY, "variables": {"after": after}},
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
        )
        edges = response.json().get("data", {}).get("posts", {}).get("edges", [])
        out: list[Candidate] = []
        for edge in edges:
            node = edge.get("node", {})
            url = node.get("website") or node.get("url")
            if not url:
                continue
            out.append(
                Candidate(
                    node.get("name", "")[:200],
                    url,
                    node.get("tagline", ""),
                    self.name,
                    float(node.get("votesCount", 0)),
                )
            )
        return out


class GitHubSource:
    name = "github"
    URL = "https://api.github.com/search/repositories"

    def __init__(
        self, http: HttpClient, token: str = "", now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self.http = http
        self.token = token
        self.now = now

    def fetch(self) -> list[Candidate]:
        since = (self.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        params: dict[str, str | int] = {
            "q": f"topic:ai created:>{since} stars:>200",
            "sort": "stars",
            "order": "desc",
            "per_page": 30,
        }
        data = self.http.get_json("github", "search.repositories", self.URL, params=params, headers=headers)
        out: list[Candidate] = []
        for item in data.get("items", []):
            url = item.get("homepage") or item.get("html_url")
            if not url:
                continue
            out.append(
                Candidate(
                    item.get("name", "")[:200],
                    url,
                    item.get("description") or "",
                    self.name,
                    float(item.get("stargazers_count", 0)),
                )
            )
        return out
