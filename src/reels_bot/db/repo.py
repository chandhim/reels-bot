"""Data access. Each method runs in its own short transaction so a crash never loses a finished step (NFR-2)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from reels_bot.db.models import (
    PIPELINE_ORDER,
    ApiUsage,
    Asset,
    GateScore,
    Idea,
    KeyValue,
    Post,
    Stat,
    StateChange,
    Video,
    VideoState,
    utcnow,
)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def make_engine(db_path: Path | str) -> Engine:
    url = "sqlite://" if str(db_path) == ":memory:" else f"sqlite:///{Path(db_path).as_posix()}"
    engine = create_engine(url, future=True)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    return engine


def migrate(engine: Engine) -> None:
    """Bring the schema to the latest Alembic revision."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")


class Repo:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._factory = sessionmaker(engine, expire_on_commit=False, future=True)

    @classmethod
    def open(cls, db_path: Path | str) -> Repo:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        engine = make_engine(db_path)
        migrate(engine)
        return cls(engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._factory()
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    # ---------- key/value state ----------
    def kv_get(self, key: str, default: Any = None) -> Any:
        with self.session() as s:
            row = s.scalar(select(KeyValue).where(KeyValue.key == key))
            return json.loads(row.value_json) if row else default

    def kv_set(self, key: str, value: Any) -> None:
        with self.session() as s:
            row = s.scalar(select(KeyValue).where(KeyValue.key == key))
            if row is None:
                s.add(KeyValue(key=key, value_json=json.dumps(value)))
            else:
                row.value_json = json.dumps(value)

    def kv_push_recent(self, key: str, value: Any, keep: int) -> list[Any]:
        items = [*list(self.kv_get(key, [])), value][-keep:]
        self.kv_set(key, items)
        return items

    # ---------- API usage ----------
    def usage_incr(self, service: str, *, error: bool = False, day: str | None = None) -> None:
        day = day or utcnow().strftime("%Y-%m-%d")
        with self.session() as s:
            row = s.scalar(select(ApiUsage).where(ApiUsage.day == day, ApiUsage.service == service))
            if row is None:
                row = ApiUsage(day=day, service=service, calls=0, errors=0)
                s.add(row)
            row.calls += 1
            if error:
                row.errors += 1

    def usage_calls(self, service: str, day: str | None = None) -> int:
        day = day or utcnow().strftime("%Y-%m-%d")
        with self.session() as s:
            row = s.scalar(select(ApiUsage).where(ApiUsage.day == day, ApiUsage.service == service))
            return row.calls if row else 0

    def usage_for_day(self, day: str | None = None) -> list[ApiUsage]:
        day = day or utcnow().strftime("%Y-%m-%d")
        with self.session() as s:
            return list(s.scalars(select(ApiUsage).where(ApiUsage.day == day).order_by(ApiUsage.service)))

    # ---------- ideas ----------
    def add_idea(self, **fields: Any) -> Idea:
        with self.session() as s:
            idea = Idea(**fields)
            s.add(idea)
            s.flush()
            return idea

    def get_idea(self, idea_id: int) -> Idea:
        with self.session() as s:
            idea = s.get(Idea, idea_id)
            if idea is None:
                raise KeyError(f"idea {idea_id} not found")
            return idea

    def update_idea(self, idea_id: int, **fields: Any) -> None:
        with self.session() as s:
            idea = s.get(Idea, idea_id)
            if idea is None:
                raise KeyError(f"idea {idea_id} not found")
            for key, value in fields.items():
                setattr(idea, key, value)

    def ideas_with_status(self, status: str) -> list[Idea]:
        with self.session() as s:
            return list(s.scalars(select(Idea).where(Idea.status == status).order_by(Idea.id)))

    def domain_used_since(self, domain: str, since: datetime) -> bool:
        """True if a video for this domain was selected or posted since `since` (FR-IDEA-3, FR-DUP-3)."""
        with self.session() as s:
            stmt = (
                select(func.count(Video.id))
                .join(Idea, Idea.id == Video.idea_id)
                .where(Idea.domain == domain, Video.created_at >= since)
                .where(Video.state != VideoState.REJECTED.value)
            )
            return (s.scalar(stmt) or 0) > 0

    def domain_seen_today(self, domain: str, since: datetime) -> bool:
        with self.session() as s:
            stmt = select(func.count(Idea.id)).where(Idea.domain == domain, Idea.created_at >= since)
            return (s.scalar(stmt) or 0) > 0

    # ---------- videos ----------
    def create_video(self, idea_id: int, fmt: str) -> Video:
        with self.session() as s:
            video = Video(idea_id=idea_id, format=fmt)
            s.add(video)
            s.flush()
            s.add(StateChange(video_id=video.id, from_state="", to_state=video.state, note="created"))
            return video

    def get_video(self, video_id: int) -> Video:
        with self.session() as s:
            video = s.get(Video, video_id)
            if video is None:
                raise KeyError(f"video {video_id} not found")
            return video

    def videos_in(self, states: Sequence[VideoState | str]) -> list[Video]:
        values = [str(state) for state in states]
        with self.session() as s:
            return list(s.scalars(select(Video).where(Video.state.in_(values)).order_by(Video.id)))

    def update_video(self, video_id: int, **fields: Any) -> Video:
        with self.session() as s:
            video = s.get(Video, video_id)
            if video is None:
                raise KeyError(f"video {video_id} not found")
            for key, value in fields.items():
                setattr(video, key, value)
            return video

    def transition(
        self, video_id: int, to_state: VideoState, note: str | None = None, **fields: Any
    ) -> Video:
        with self.session() as s:
            video = s.get(Video, video_id)
            if video is None:
                raise KeyError(f"video {video_id} not found")
            from_state = video.state
            video.state = to_state.value
            if to_state in PIPELINE_ORDER:
                video.last_good_state = to_state.value
            for key, value in fields.items():
                setattr(video, key, value)
            s.add(StateChange(video_id=video_id, from_state=from_state, to_state=to_state.value, note=note))
            return video

    def state_history(self, video_id: int) -> list[StateChange]:
        with self.session() as s:
            stmt = select(StateChange).where(StateChange.video_id == video_id).order_by(StateChange.id)
            return list(s.scalars(stmt))

    def recent_videos(self, limit: int, states: Sequence[str] | None = None) -> list[Video]:
        with self.session() as s:
            stmt = select(Video).order_by(Video.id.desc()).limit(limit)
            if states:
                stmt = stmt.where(Video.state.in_(list(states)))
            return list(s.scalars(stmt))

    def posted_videos_since(self, since: datetime) -> list[Video]:
        with self.session() as s:
            stmt = select(Video).where(Video.posted_at.is_not(None), Video.posted_at >= since)
            return list(s.scalars(stmt))

    # ---------- assets ----------
    def add_asset(
        self,
        video_id: int,
        kind: str,
        path: Path | str,
        duration_s: float | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Asset:
        with self.session() as s:
            asset = Asset(
                video_id=video_id,
                kind=kind,
                path=str(path),
                duration_s=duration_s,
                meta_json=json.dumps(meta or {}),
            )
            s.add(asset)
            s.flush()
            return asset

    def assets(self, video_id: int, kind: str | None = None) -> list[Asset]:
        with self.session() as s:
            stmt = select(Asset).where(Asset.video_id == video_id)
            if kind:
                stmt = stmt.where(Asset.kind == kind)
            return list(s.scalars(stmt.order_by(Asset.id)))

    def delete_assets(self, video_id: int, kind: str) -> None:
        with self.session() as s:
            for asset in s.scalars(select(Asset).where(Asset.video_id == video_id, Asset.kind == kind)):
                s.delete(asset)

    def recent_asset_meta(self, kind: str, limit_videos: int) -> list[dict[str, Any]]:
        """Meta of assets of `kind` across the last N videos (FR-BRL-2, FR-RND-5)."""
        with self.session() as s:
            recent_ids = list(s.scalars(select(Video.id).order_by(Video.id.desc()).limit(limit_videos)))
            if not recent_ids:
                return []
            stmt = select(Asset).where(Asset.kind == kind, Asset.video_id.in_(recent_ids))
            return [json.loads(a.meta_json) for a in s.scalars(stmt)]

    # ---------- gate scores ----------
    def add_gate_score(self, **fields: Any) -> GateScore:
        with self.session() as s:
            row = GateScore(**fields)
            s.add(row)
            s.flush()
            return row

    def gate_scores(self, video_id: int) -> list[GateScore]:
        with self.session() as s:
            return list(
                s.scalars(select(GateScore).where(GateScore.video_id == video_id).order_by(GateScore.id))
            )

    # ---------- posts ----------
    def get_post(self, video_id: int, platform: str) -> Post | None:
        with self.session() as s:
            return s.scalar(select(Post).where(Post.video_id == video_id, Post.platform == platform))

    def upsert_post(self, video_id: int, platform: str, **fields: Any) -> Post:
        with self.session() as s:
            post = s.scalar(select(Post).where(Post.video_id == video_id, Post.platform == platform))
            if post is None:
                post = Post(video_id=video_id, platform=platform, status=fields.pop("status", "uploading"))
                s.add(post)
            for key, value in fields.items():
                setattr(post, key, value)
            s.flush()
            return post

    def posts_for_video(self, video_id: int) -> list[Post]:
        with self.session() as s:
            return list(s.scalars(select(Post).where(Post.video_id == video_id)))

    def recent_posts(
        self, limit: int, platform: str | None = None, status: str | None = "posted"
    ) -> list[Post]:
        with self.session() as s:
            stmt = select(Post).order_by(Post.posted_at.desc(), Post.id.desc()).limit(limit)
            if platform:
                stmt = stmt.where(Post.platform == platform)
            if status:
                stmt = stmt.where(Post.status == status)
            return list(s.scalars(stmt))

    def latest_publish_attempts(self, limit: int) -> list[Post]:
        with self.session() as s:
            stmt = (
                select(Post)
                .where(Post.status.in_(["posted", "failed"]))
                .order_by(Post.id.desc())
                .limit(limit)
            )
            return list(s.scalars(stmt))

    def posts_in_window(self, platform: str, since: datetime) -> int:
        with self.session() as s:
            stmt = select(func.count(Post.id)).where(
                Post.platform == platform, Post.status == "posted", Post.posted_at >= since
            )
            return s.scalar(stmt) or 0

    def update_post(self, post_id: int, **fields: Any) -> None:
        with self.session() as s:
            post = s.get(Post, post_id)
            if post is None:
                raise KeyError(f"post {post_id} not found")
            for key, value in fields.items():
                setattr(post, key, value)

    # ---------- stats ----------
    def get_stat(self, post_id: int, checkpoint: str) -> Stat | None:
        with self.session() as s:
            return s.scalar(select(Stat).where(Stat.post_id == post_id, Stat.checkpoint == checkpoint))

    def add_stat(self, **fields: Any) -> Stat:
        with self.session() as s:
            row = Stat(**fields)
            s.add(row)
            s.flush()
            return row

    def stats_since(self, since: datetime, checkpoint: str | None = None) -> list[tuple[Post, Stat]]:
        with self.session() as s:
            stmt = select(Post, Stat).join(Stat, Stat.post_id == Post.id).where(Post.posted_at >= since)
            if checkpoint:
                stmt = stmt.where(Stat.checkpoint == checkpoint)
            return [(p, st) for p, st in s.execute(stmt).all()]

    def views_between(self, start: datetime, end: datetime) -> int:
        """Total views of posts published in [start, end), using the latest stat per post."""
        with self.session() as s:
            posts = list(s.scalars(select(Post).where(Post.posted_at >= start, Post.posted_at < end)))
            total = 0
            for post in posts:
                stat = s.scalar(
                    select(Stat).where(Stat.post_id == post.id).order_by(Stat.collected_at.desc()).limit(1)
                )
                total += stat.views if stat else 0
            return total

    def since(self, days: float) -> datetime:
        return utcnow() - timedelta(days=days)
