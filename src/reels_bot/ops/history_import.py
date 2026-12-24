"""Bring posted videos over from another copy of reels-bot, so their tools are not covered again."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from reels_bot.db.models import GateScore, Idea, Post, Stat, StateChange, Video, VideoState
from reels_bot.db.repo import Repo

NOTE = "imported from another copy"


def _columns(row: Any, *skip: str) -> dict[str, Any]:
    return {c.key: getattr(row, c.key) for c in row.__table__.columns if c.key not in {"id", *skip}}


def _already_here(target: Session, posts: list[Post]) -> bool:
    return any(
        p.remote_id and target.scalar(select(Post.id).where(Post.platform == p.platform, Post.remote_id == p.remote_id))
        for p in posts
    )


def _copy_idea(source: Session, target: Session, idea_id: int) -> int:
    old = source.get(Idea, idea_id)
    if old is None:
        raise ValueError(f"idea {idea_id} is missing from the other copy")
    idea = target.scalar(select(Idea).where(func.lower(Idea.domain) == old.domain.lower()))
    if idea is None:
        idea = Idea(**_columns(old))
        target.add(idea)
    idea.status = "selected"
    target.flush()
    return idea.id


def _copy_video(source: Session, target: Session, old: Video, posts: list[Post]) -> int:
    ideas = {old.idea_id: _copy_idea(source, target, old.idea_id)}
    tools = json.loads(old.tools_json or "[]")
    for tool in tools:
        old_id = int(tool["idea_id"])
        if old_id not in ideas:
            ideas[old_id] = _copy_idea(source, target, old_id)
    moved = [{**tool, "idea_id": ideas[int(tool["idea_id"])]} for tool in tools]
    # The files stay with the other copy, so this one treats them as already cleaned up.
    video = Video(
        **_columns(old, "idea_id", "tools_json", "cleaned"),
        idea_id=ideas[old.idea_id],
        tools_json=json.dumps(moved),
        cleaned=True,
    )
    target.add(video)
    target.flush()
    target.add(StateChange(video_id=video.id, from_state="", to_state=video.state, note=NOTE))
    for score in source.scalars(select(GateScore).where(GateScore.video_id == old.id)):
        target.add(GateScore(**_columns(score, "video_id"), video_id=video.id))
    for post in posts:
        copy = Post(**_columns(post, "video_id"), video_id=video.id)
        target.add(copy)
        target.flush()
        for stat in source.scalars(select(Stat).where(Stat.post_id == post.id)):
            target.add(Stat(**_columns(stat, "post_id"), post_id=copy.id))
    return video.id


def import_history(repo: Repo, other_db: Path) -> list[int]:
    """Copy posted videos that are not here yet; returns their new ids. The other database is only read."""
    if not other_db.is_file():
        raise ValueError(f"No database at {other_db}")
    engine = create_engine(f"sqlite:///file:{quote(other_db.resolve().as_posix(), safe='/: ')}?mode=ro&uri=true")
    added: list[int] = []
    try:
        with Session(engine) as source, repo.session() as target:
            posted = select(Video).where(Video.state == VideoState.POSTED.value).order_by(Video.posted_at)
            for video in source.scalars(posted):
                posts = list(source.scalars(select(Post).where(Post.video_id == video.id)))
                if posts and not _already_here(target, posts):
                    added.append(_copy_video(source, target, video, posts))
    finally:
        engine.dispose()
    return added
