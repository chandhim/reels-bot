"""Idea filtering and scoring (FR-IDEA-2..4, FR-LEARN-2, FR-FMT-3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from reels_bot.config import AppConfig
from reels_bot.db.models import Idea
from reels_bot.db.repo import Repo
from reels_bot.formats import FORMATS
from reels_bot.ideas.sources import domain_of
from reels_bot.interfaces import LLM, Candidate, IdeaSource, PageLoader
from reels_bot.ops.log import QuotaExceeded, log_event
from reels_bot.record.detect import blocked_reason
from reels_bot.script import prompts

AFFILIATE_BONUS = 1.0
SCORE_PAGE_CHARS = 3000
DEMO_WEIGHT = 2  # videos that only scroll past a homepage fail the score gate, however new the tool is

SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string"},
        "blocked": {"type": "boolean"},
        "novelty": {"type": "number"},
        "demo": {"type": "number"},
        "appeal": {"type": "number"},
        "suggested_format": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["category", "blocked", "novelty", "demo", "appeal", "suggested_format"],
}

# Hosts that are platforms, not tools: their pages don't demo one product.
_NON_TOOL_HOSTS = {
    "github.com",
    "producthunt.com",
    "news.ycombinator.com",
    "twitter.com",
    "x.com",
    "youtube.com",
}


@dataclass(frozen=True)
class ScoredIdea:
    idea_id: int
    score: float


def clamp(value: Any, low: float = 1, high: float = 10) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low


def affiliate_for(domain: str, affiliates: dict[str, str]) -> str | None:
    for key, url in affiliates.items():
        key_domain = key.lower().removeprefix("www.")
        if domain == key_domain or domain.endswith("." + key_domain):
            return url
    return None


class IdeaService:
    def __init__(
        self,
        repo: Repo,
        config: AppConfig,
        llm: LLM,
        pages: PageLoader,
        category_bonus: dict[str, float] | None = None,
    ) -> None:
        self.repo = repo
        self.config = config
        self.llm = llm
        self.pages = pages
        self.category_bonus = category_bonus or {}

    def collect(self, sources: list[IdeaSource]) -> list[Candidate]:
        """FR-IDEA-1: one failing source never stops the others."""
        found: list[Candidate] = []
        for source in sources:
            try:
                items = source.fetch()
                log_event("ideas_fetched", source=source.name, count=len(items))
                found.extend(items)
            except Exception as exc:
                log_event("idea_source_failed", source=source.name, error=str(exc)[:300])
        return found

    def store(self, candidates: list[Candidate]) -> list[Idea]:
        """FR-IDEA-2: store, removing duplicates by domain (within this batch and the last day)."""
        stored: list[Idea] = []
        seen: set[str] = set()
        since = self.repo.since(1)
        for cand in sorted(candidates, key=lambda c: -c.source_score):
            domain = domain_of(cand.url)
            if not domain or domain in seen or self.repo.domain_seen_today(domain, since):
                continue
            seen.add(domain)
            stored.append(
                self.repo.add_idea(
                    name=cand.name,
                    url=cand.url,
                    domain=domain,
                    description=cand.description[:1000],
                    source=cand.source,
                    source_score=cand.source_score,
                )
            )
        return stored

    def _skip(self, idea: Idea, reason: str) -> None:
        self.repo.update_idea(idea.id, status="skipped", skip_reason=reason)
        log_event("idea_skipped", idea_id=idea.id, domain=idea.domain, reason=reason)

    def evaluate(self, idea: Idea) -> float | None:
        """FR-IDEA-3 filters then FR-IDEA-4 scoring. Returns the score, or None if skipped."""
        cfg = self.config.ideas
        if idea.domain in {d.lower() for d in cfg.blocklist_domains}:
            self._skip(idea, "domain on blocklist")
            return None
        if self.repo.domain_used_since(idea.domain, self.repo.since(cfg.domain_cooldown_days)):
            self._skip(idea, f"domain covered in the last {cfg.domain_cooldown_days} days")
            return None
        try:
            page = self.pages.load(idea.url)
        except Exception as exc:
            self._skip(idea, f"homepage did not load: {str(exc)[:200]}")
            return None
        reason = blocked_reason(page)
        if reason:
            self._skip(idea, reason)
            return None
        final_domain = domain_of(page.final_url or idea.url)
        if final_domain in _NON_TOOL_HOSTS and idea.source != "github":
            self._skip(idea, f"homepage is on {final_domain}, not the tool's own site")
            return None
        if final_domain and final_domain != idea.domain:
            if final_domain in {d.lower() for d in cfg.blocklist_domains} or self.repo.domain_used_since(
                final_domain, self.repo.since(cfg.domain_cooldown_days)
            ):
                self._skip(idea, f"redirects to {final_domain}, which is blocked or recently covered")
                return None
            self.repo.update_idea(idea.id, domain=final_domain, url=page.final_url)
        prompt = prompts.render(
            "score_idea",
            name=idea.name,
            url=page.final_url or idea.url,
            description=idea.description,
            page_text=page.text[:SCORE_PAGE_CHARS],
            blocked_categories=", ".join(cfg.blocked_categories),
            formats=", ".join(self.config.formats),
        )
        result = self.llm.generate_json(self.config.gemini.text_model, prompt, SCORE_SCHEMA)
        category = str(result.get("category", "")).strip().lower()[:60]
        if result.get("blocked") or category in cfg.blocked_categories:
            self.repo.update_idea(idea.id, category=category)
            self._skip(idea, f"blocked category: {category}")
            return None
        demo = clamp(result.get("demo")) * DEMO_WEIGHT
        score = (clamp(result.get("novelty")) + demo + clamp(result.get("appeal"))) / (2 + DEMO_WEIGHT)
        if affiliate_for(final_domain or idea.domain, self.config.affiliates):
            score += AFFILIATE_BONUS
        score += self.category_bonus.get(category, 0.0)
        suggested = str(result.get("suggested_format", ""))
        self.repo.update_idea(
            idea.id,
            category=category,
            ai_score=round(score, 2),
            suggested_format=suggested if suggested in FORMATS else None,
        )
        return score

    def rank(self, ideas: list[Idea]) -> list[ScoredIdea]:
        scored: list[ScoredIdea] = []
        for idea in ideas:
            try:
                score = self.evaluate(idea)
            except QuotaExceeded:
                raise  # the idea is fine: leave it, and the rest, for the next run
            except Exception as exc:
                self._skip(idea, f"scoring failed: {str(exc)[:200]}")
                continue
            if score is not None:
                scored.append(ScoredIdea(idea.id, score))
        scored.sort(key=lambda s: -s.score)
        return scored
