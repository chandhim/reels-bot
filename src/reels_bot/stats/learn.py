"""Learning loop: performance scores, best examples, category bonus, weekly report (FR-LEARN-1..3)."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from reels_bot.db.models import Video, VideoState, utcnow
from reels_bot.db.repo import Repo

BASELINE_POSTS = 30
TOP_EXAMPLES = 10
MAX_CATEGORY_BONUS = 1.5


def update_performance(repo: Repo) -> int:
    """FR-LEARN-1: 48-hour views divided by the platform average over the last 30 posts."""
    updated = 0
    for platform in ("youtube", "instagram", "facebook"):
        posts = repo.recent_posts(BASELINE_POSTS, platform=platform)
        views = {}
        for post in posts:
            stat = repo.get_stat(post.id, "48h")
            if stat is not None:
                views[post.id] = stat.views
        if not views:
            continue
        average = sum(views.values()) / len(views)
        for post_id, v in views.items():
            repo.update_post(post_id, performance=round(v / average, 3) if average > 0 else 1.0)
            updated += 1
    return updated


def _video_performance(repo: Repo, since: datetime) -> list[tuple[Video, float]]:
    scores: dict[int, list[float]] = defaultdict(list)
    for post in repo.recent_posts(500):
        if post.performance is not None and post.posted_at and post.posted_at >= since:
            scores[post.video_id].append(post.performance)
    out = []
    for video_id, values in scores.items():
        out.append((repo.get_video(video_id), sum(values) / len(values)))
    return sorted(out, key=lambda item: -item[1])


def best_examples(repo: Repo, limit: int = TOP_EXAMPLES, days: int = 90) -> list[str]:
    """FR-LEARN-2: hooks and titles of the best posts, for the script prompt."""
    examples = []
    for video, _score in _video_performance(repo, utcnow() - timedelta(days=days))[:limit]:
        if not video.script_json:
            continue
        script = json.loads(video.script_json)
        examples.append(f"Title: {script.get('title', '')} | Hook: {script.get('hook', '')}")
    return examples


def category_bonus(repo: Repo, days: int = 60) -> dict[str, float]:
    """FR-LEARN-2: score bonus for ideas in the best-performing categories."""
    by_category: dict[str, list[float]] = defaultdict(list)
    for video, score in _video_performance(repo, utcnow() - timedelta(days=days)):
        category = repo.get_idea(video.idea_id).category
        if category:
            by_category[category].append(score)
    bonus = {}
    for category, values in by_category.items():
        avg = sum(values) / len(values)
        if avg > 1.0:
            bonus[category] = round(min(MAX_CATEGORY_BONUS, avg - 1.0), 2)
    return bonus


def weekly_report(repo: Repo, reports_dir: Path, now: datetime | None = None) -> Path:
    """FR-LEARN-3: posts, views, best and worst videos, rejects and reasons."""
    now = now or utcnow()
    since = now - timedelta(days=7)
    rows = repo.stats_since(since)
    latest: dict[int, tuple[str, int, int]] = {}
    for post, stat in rows:
        prev = latest.get(post.id)
        if prev is None or stat.checkpoint == "7d":
            latest[post.id] = (post.platform, post.video_id, stat.views)
    posts = [p for p in repo.recent_posts(200) if p.posted_at and p.posted_at >= since]
    total_views = sum(v for _, _, v in latest.values())
    per_video: dict[int, int] = defaultdict(int)
    for _platform, video_id, views in latest.values():
        per_video[video_id] += views
    ranked = sorted(per_video.items(), key=lambda kv: -kv[1])
    rejects = [v for v in repo.recent_videos(200, [VideoState.REJECTED.value]) if v.created_at >= since]

    def title(video_id: int) -> str:
        video = repo.get_video(video_id)
        if not video.script_json:
            return f"video {video_id}"
        return str(json.loads(video.script_json).get("title", f"video {video_id}"))

    best = [f"- {title(vid)}: {views} views" for vid, views in ranked[:3]] or ["- none yet"]
    worst = [f"- {title(vid)}: {views} views" for vid, views in ranked[-3:][::-1]] or ["- none yet"]
    reject_lines = [f"- video {v.id}: {v.reject_reason}" for v in rejects] or ["- none"]
    platforms = ", ".join(sorted({p.platform for p in posts})) or "none"
    lines = [
        f"# reels-bot weekly report, {since:%Y-%m-%d} to {now:%Y-%m-%d}",
        "",
        f"- Posts published: {len(posts)} ({platforms})",
        f"- Views counted so far: {total_views}",
        f"- Videos rejected: {len(rejects)}",
        "",
        "## Best videos",
        *best,
        "",
        "## Worst videos",
        *worst,
        "",
        "## Rejects and reasons",
        *reject_lines,
        "",
    ]
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{now:%Y-%m-%d}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
