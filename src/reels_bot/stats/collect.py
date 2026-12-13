"""Collect post stats at 48 hours and 7 days (FR-STAT-1..3)."""

from __future__ import annotations

from datetime import datetime, timedelta

from reels_bot.db.models import utcnow
from reels_bot.db.repo import Repo
from reels_bot.interfaces import StatsSource
from reels_bot.ops.log import log_event

CHECKPOINTS = {"48h": timedelta(hours=48), "7d": timedelta(days=7)}
LOOKBACK_DAYS = 30


def collect_stats(repo: Repo, sources: dict[str, StatsSource], now: datetime | None = None) -> int:
    now = now or utcnow()
    collected = 0
    for post in repo.recent_posts(500, status="posted"):
        if (
            post.posted_at is None
            or post.remote_id is None
            or post.posted_at < now - timedelta(days=LOOKBACK_DAYS)
        ):
            continue
        source = sources.get(post.platform)
        if source is None:
            continue
        for checkpoint, age in CHECKPOINTS.items():
            if now - post.posted_at < age or repo.get_stat(post.id, checkpoint) is not None:
                continue
            try:
                m = source.metrics(post.remote_id)
            except Exception as exc:
                log_event("stats_failed", post_id=post.id, platform=post.platform, error=str(exc)[:200])
                continue
            repo.add_stat(
                post_id=post.id,
                checkpoint=checkpoint,
                views=m.views,
                likes=m.likes,
                comments=m.comments,
                shares=m.shares,
                saves=m.saves,
                avg_view_pct=m.avg_view_pct,
                collected_at=now,
            )
            collected += 1
    return collected
