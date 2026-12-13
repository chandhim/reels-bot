"""SQLAlchemy models (SRS section 5). All times are UTC."""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class VideoState(enum.StrEnum):
    IDEA_SELECTED = "idea_selected"
    SCRIPTED = "scripted"
    RECORDED = "recorded"
    VOICED = "voiced"
    BROLL_READY = "broll_ready"
    RENDERED = "rendered"
    CHECKED = "checked"
    QUEUED = "queued"
    POSTED = "posted"
    FAILED = "failed"
    REJECTED = "rejected"


PIPELINE_ORDER: tuple[VideoState, ...] = (
    VideoState.IDEA_SELECTED,
    VideoState.SCRIPTED,
    VideoState.RECORDED,
    VideoState.VOICED,
    VideoState.BROLL_READY,
    VideoState.RENDERED,
    VideoState.CHECKED,
    VideoState.QUEUED,
    VideoState.POSTED,
)


class Base(DeclarativeBase):
    pass


class _Row:
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class Idea(_Row, Base):
    __tablename__ = "ideas"

    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(500))
    domain: Mapped[str] = mapped_column(String(200), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(40))
    source_score: Mapped[float] = mapped_column(Float, default=0)
    category: Mapped[str | None] = mapped_column(String(60), nullable=True)
    ai_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    suggested_format: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | selected | skipped
    skip_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Video(_Row, Base):
    __tablename__ = "videos"

    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id"))
    state: Mapped[str] = mapped_column(String(20), default=VideoState.IDEA_SELECTED.value, index=True)
    last_good_state: Mapped[str] = mapped_column(String(20), default=VideoState.IDEA_SELECTED.value)
    format: Mapped[str] = mapped_column(String(40), default="tool_spotlight")
    voice: Mapped[str | None] = mapped_column(String(40), nullable=True)
    script_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{"idea_id", "name", "url", "domain", "page_text"}] - one entry per tool shown (FR-FMT-1)
    tools_json: Mapped[str] = mapped_column(Text, default="[]")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    gate_attempts: Mapped[int] = mapped_column(Integer, default=0)
    feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    slot_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cleaned: Mapped[bool] = mapped_column(Boolean, default=False)


class StateChange(_Row, Base):
    """Audit trail of every state change (AT-1)."""

    __tablename__ = "state_changes"

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    from_state: Mapped[str] = mapped_column(String(20))
    to_state: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Asset(_Row, Base):
    __tablename__ = "assets"

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # recording, voice, broll, captions, music, render
    path: Mapped[str] = mapped_column(String(500))
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")


class GateScore(_Row, Base):
    __tablename__ = "gate_scores"

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    hook: Mapped[float] = mapped_column(Float)
    clarity: Mapped[float] = mapped_column(Float)
    usefulness: Mapped[float] = mapped_column(Float)
    visual: Mapped[float] = mapped_column(Float)
    reasons_json: Mapped[str] = mapped_column(Text, default="{}")
    passed: Mapped[bool] = mapped_column(Boolean)


class Post(_Row, Base):
    __tablename__ = "posts"
    __table_args__ = (UniqueConstraint("video_id", "platform", name="uq_posts_video_platform"),)

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), index=True)
    platform: Mapped[str] = mapped_column(String(20))
    remote_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # uploading | posted | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verified: Mapped[bool] = mapped_column(
        Boolean, default=False
    )  # platform confirmed processing (FR-PUB-YT-5)
    performance: Mapped[float | None] = mapped_column(Float, nullable=True)


class Stat(_Row, Base):
    __tablename__ = "stats"
    __table_args__ = (UniqueConstraint("post_id", "checkpoint", name="uq_stats_post_checkpoint"),)

    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id"), index=True)
    checkpoint: Mapped[str] = mapped_column(String(8))  # 48h | 7d
    views: Mapped[int] = mapped_column(Integer, default=0)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments: Mapped[int] = mapped_column(Integer, default=0)
    shares: Mapped[int] = mapped_column(Integer, default=0)
    saves: Mapped[int] = mapped_column(Integer, default=0)
    avg_view_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KeyValue(_Row, Base):
    __tablename__ = "state"

    key: Mapped[str] = mapped_column(String(80), unique=True)
    value_json: Mapped[str] = mapped_column(Text, default="null")


class ApiUsage(_Row, Base):
    __tablename__ = "api_usage"
    __table_args__ = (UniqueConstraint("day", "service", name="uq_usage_day_service"),)

    day: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD (UTC)
    service: Mapped[str] = mapped_column(String(40))
    calls: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
