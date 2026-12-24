"""Data aggregation and safe admin actions for the local reels-bot dashboard."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from reels_bot.config import Settings, load_app_config
from reels_bot.control import APPROVED_KEY, HELD_KEY, VideoControl, marked, stop_requested
from reels_bot.db.models import (
    PIPELINE_ORDER,
    ApiUsage,
    Asset,
    GateScore,
    Idea,
    Post,
    Stat,
    StateChange,
    Video,
    VideoState,
    utcnow,
)
from reels_bot.db.repo import Repo
from reels_bot.doctor import check_settings
from reels_bot.ops.alerts import NullAlerter
from reels_bot.ops.killswitch import EVENTS_KEY, KillSwitch
from reels_bot.ops.progress import read_last_run, read_progress
from reels_bot.ops.scheduler import effective_posts_per_day
from reels_bot.ops.tokens import TokenStore, days_left
from reels_bot.recovery import NotRetryable, check_retryable, diagnose

WORK_RETENTION_DAYS = 7


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


def _safe_json(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return fallback


def _gate_avg(gs: GateScore) -> float:
    return round((gs.hook + gs.clarity + gs.usefulness + gs.visual) / 4.0, 2)


class DashboardData:
    """Read-heavy query layer + safe operational actions for the admin dashboard."""

    def __init__(self, settings: Settings, repo: Repo) -> None:
        self.settings = settings
        self.repo = repo
        self.killswitch = KillSwitch(repo, settings.config.killswitch, NullAlerter())

    # ---------------------------------------------------------------- overview
    def overview(self) -> dict[str, Any]:
        cfg = self.settings.config
        pause = self.killswitch.state()
        now = utcnow()
        today = now.strftime("%Y-%m-%d")

        with self.repo.session() as s:
            state_rows = s.execute(select(Video.state, func.count(Video.id)).group_by(Video.state)).all()
            state_counts: dict[str, int] = {str(st): int(cnt) for st, cnt in state_rows}

            idea_rows = s.execute(select(Idea.status, func.count(Idea.id)).group_by(Idea.status)).all()
            idea_counts: dict[str, int] = {str(st): int(cnt) for st, cnt in idea_rows}

            total_posts = int(s.scalar(select(func.count(Post.id)).where(Post.status == "posted")) or 0)
            failed_posts = int(s.scalar(select(func.count(Post.id)).where(Post.status == "failed")) or 0)

            gate_rows = list(s.scalars(select(GateScore)))
            avg_gate = round(sum(_gate_avg(g) for g in gate_rows) / len(gate_rows), 2) if gate_rows else None
            gate_pass_rate = (
                round(sum(1 for g in gate_rows if g.passed) / len(gate_rows) * 100, 1) if gate_rows else None
            )

            cutoff_day = (now - timedelta(days=6)).strftime("%Y-%m-%d")
            usage_rows = list(
                s.scalars(
                    select(ApiUsage)
                    .where(ApiUsage.day >= cutoff_day)
                    .order_by(ApiUsage.day.asc(), ApiUsage.service.asc())
                )
            )

        total_videos = sum(state_counts.values())
        in_progress_states = [
            VideoState.IDEA_SELECTED.value,
            VideoState.SCRIPTED.value,
            VideoState.RECORDED.value,
            VideoState.VOICED.value,
            VideoState.BROLL_READY.value,
            VideoState.RENDERED.value,
            VideoState.CHECKED.value,
        ]
        in_progress_count = sum(state_counts.get(st, 0) for st in in_progress_states)

        funnel = [{"state": st.value, "count": state_counts.get(st.value, 0)} for st in PIPELINE_ORDER]

        today_usage: list[dict[str, Any]] = [
            {"service": u.service, "calls": u.calls, "errors": u.errors} for u in usage_rows if u.day == today
        ]
        gemini_calls_today = sum(u.calls for u in usage_rows if u.day == today and u.service == "gemini")
        total_calls_today = sum(u.calls for u in usage_rows if u.day == today)
        total_errors_today = sum(u.errors for u in usage_rows if u.day == today)

        usage_by_day: dict[str, dict[str, int]] = {}
        for offset in range(6, -1, -1):
            d = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
            usage_by_day[d] = {"calls": 0, "errors": 0}
        for u in usage_rows:
            if u.day in usage_by_day:
                usage_by_day[u.day]["calls"] += u.calls
                usage_by_day[u.day]["errors"] += u.errors
        usage_trend = [{"day": d, **vals} for d, vals in usage_by_day.items()]

        return {
            "generated_at": _iso(now),
            "system": {
                "dry_run": cfg.dry_run,
                "paused": pause.paused,
                "pause_kind": pause.kind,
                "pause_reason": pause.reason,
                "pause_since": pause.since,
                "pause_until": pause.until,
                "posts_per_day_config": cfg.posts_per_day,
                "posts_per_day_effective": self.posts_per_day(),
                "require_approval": cfg.require_approval,
                "review_scripts": cfg.review_scripts,
                "slots": cfg.slots,
                "produce_at": cfg.produce_at,
                "timezone_local": cfg.timezone_local,
                "audience_timezone": cfg.audience_timezone,
                "formats": list(cfg.formats),
                "voices": list(cfg.voice.voices),
                "gemini": {
                    "text_model": cfg.gemini.text_model,
                    "judge_model": cfg.gemini.judge_model,
                    "embed_model": cfg.gemini.embed_model,
                    "max_calls_per_day": cfg.gemini.max_calls_per_day,
                    "calls_today": gemini_calls_today,
                },
                "quality": cfg.quality.model_dump(),
                "killswitch": cfg.killswitch.model_dump(),
                "ideas_config": cfg.ideas.model_dump(),
                "alerts_channel": cfg.alerts.channel,
            },
            "kpis": {
                "total_videos": total_videos,
                "queued": state_counts.get(VideoState.QUEUED.value, 0),
                "posted": state_counts.get(VideoState.POSTED.value, 0),
                "in_progress": in_progress_count,
                "failed": state_counts.get(VideoState.FAILED.value, 0),
                "rejected": state_counts.get(VideoState.REJECTED.value, 0),
                "ideas_total": sum(idea_counts.values()),
                "ideas_new": idea_counts.get("new", 0),
                "ideas_selected": idea_counts.get("selected", 0),
                "ideas_skipped": idea_counts.get("skipped", 0),
                "posts_published": total_posts,
                "posts_failed": failed_posts,
                "avg_gate_score": avg_gate,
                "gate_pass_rate": gate_pass_rate,
                "api_calls_today": total_calls_today,
                "api_errors_today": total_errors_today,
            },
            "funnel": funnel,
            "state_counts": state_counts,
            "platforms": self._platform_health(),
            "usage_today": today_usage,
            "usage_trend": usage_trend,
            "killswitch_events": list(reversed(self.repo.kv_get(EVENTS_KEY, [])))[:20],
        }

    def posts_per_day(self) -> int:
        posts = self.repo.recent_posts(1_000_000)
        first_at = posts[-1].posted_at if posts else None
        configured = self.settings.config.posts_per_day
        return effective_posts_per_day(configured, self.killswitch.last_event_at(), first_at, utcnow())

    def _platform_health(self) -> list[dict[str, Any]]:
        cfg = self.settings.config.platforms
        store = TokenStore(self.settings.paths.tokens)
        out: list[dict[str, Any]] = []

        for name, enabled in (
            ("youtube", cfg.youtube.enabled),
            ("instagram", cfg.instagram.enabled),
            ("facebook", cfg.facebook.enabled),
        ):
            token = store.load(name)
            signed_in = token is not None
            left = days_left(token.get("expires_at")) if isinstance(token, dict) else None
            out.append(
                {
                    "name": name,
                    "enabled": enabled,
                    "signed_in": signed_in,
                    "days_left": round(left, 1) if left is not None else None,
                }
            )
        return out

    # ---------------------------------------------------------------- progress
    def progress(self) -> dict[str, Any]:
        """The run in progress (started here or by the schedule) and how the last one ended."""
        names: dict[int, str] = {}
        current = read_progress(self.repo)
        last = read_last_run(self.repo)
        ids = [r["video_id"] for r in (last or {}).get("results", [])]
        if current and current.get("video_id"):
            ids.append(current["video_id"])
        if ids:
            with self.repo.session() as s:
                rows = s.execute(select(Video.id, Idea.name).join(Idea).where(Video.id.in_(ids))).all()
            names = {int(vid): str(name) for vid, name in rows}
        if current:
            current = {**current, "stopping": stop_requested(self.repo)}
            current = {**current, "video_name": names.get(current.get("video_id") or 0)}
        if last:
            last = {**last, "results": [{**r, "name": names.get(r["video_id"])} for r in last.get("results", [])]}
        return {"progress": current, "last_run": last}

    def running_video_id(self) -> int | None:
        current = read_progress(self.repo)
        return current.get("video_id") if current else None

    # ------------------------------------------------------------------ videos
    def list_videos(
        self,
        *,
        state: str | None = None,
        fmt: str | None = None,
        query: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.repo.session() as s:
            stmt = select(Video, Idea).join(Idea, Idea.id == Video.idea_id).order_by(Video.id.desc())
            if state and state != "all":
                if state == "in_progress":
                    stmt = stmt.where(
                        Video.state.in_(
                            [
                                VideoState.IDEA_SELECTED.value,
                                VideoState.SCRIPTED.value,
                                VideoState.RECORDED.value,
                                VideoState.VOICED.value,
                                VideoState.BROLL_READY.value,
                                VideoState.RENDERED.value,
                                VideoState.CHECKED.value,
                            ]
                        )
                    )
                else:
                    stmt = stmt.where(Video.state == state)
            if fmt and fmt != "all":
                stmt = stmt.where(Video.format == fmt)
            rows = list(s.execute(stmt.limit(limit * 2 if query else limit)).all())
            video_ids = [v.id for v, _ in rows]

            gates_by_vid: dict[int, list[GateScore]] = {}
            assets_by_vid: dict[int, list[Asset]] = {}
            posts_by_vid: dict[int, list[Post]] = {}

            if video_ids:
                for g in s.scalars(
                    select(GateScore).where(GateScore.video_id.in_(video_ids)).order_by(GateScore.id.asc())
                ):
                    gates_by_vid.setdefault(g.video_id, []).append(g)
                for a in s.scalars(select(Asset).where(Asset.video_id.in_(video_ids))):
                    assets_by_vid.setdefault(a.video_id, []).append(a)
                for p in s.scalars(select(Post).where(Post.video_id.in_(video_ids))):
                    posts_by_vid.setdefault(p.video_id, []).append(p)

        q = (query or "").strip().lower()
        running_id = self.running_video_id()
        approved, held = marked(self.repo, APPROVED_KEY), marked(self.repo, HELD_KEY)
        items: list[dict[str, Any]] = []
        for v, idea in rows:
            if q:
                haystack = (
                    f"{v.id} {idea.name} {idea.domain} {v.format} {v.state}"
                    f" {v.reject_reason or ''} {v.last_error or ''}"
                ).lower()
                if q not in haystack:
                    continue
            gates = gates_by_vid.get(v.id, [])
            latest_gate = gates[-1] if gates else None
            assets = assets_by_vid.get(v.id, [])
            render_asset = next((a for a in assets if a.kind == "render" and Path(a.path).exists()), None)
            rec_asset = next((a for a in assets if a.kind == "recording" and Path(a.path).exists()), None)
            posts = posts_by_vid.get(v.id, [])
            diagnosis = diagnose(v, gates, running=v.id == running_id, held=v.id in held)

            items.append(
                {
                    "id": v.id,
                    "idea_id": v.idea_id,
                    "idea_name": idea.name,
                    "idea_url": idea.url,
                    "domain": idea.domain,
                    "source": idea.source,
                    "ai_score": idea.ai_score,
                    "state": v.state,
                    "last_good_state": v.last_good_state,
                    "format": v.format,
                    "voice": v.voice,
                    "attempts": v.attempts,
                    "gate_attempts": v.gate_attempts,
                    "diagnosis": diagnosis.to_dict() if diagnosis else None,
                    "running": v.id == running_id,
                    "approved": v.id in approved,
                    "reject_reason": v.reject_reason,
                    "last_error": v.last_error,
                    "slot_at": _iso(v.slot_at),
                    "created_at": _iso(v.created_at),
                    "updated_at": _iso(v.updated_at),
                    "posted_at": _iso(v.posted_at),
                    "cleaned": v.cleaned,
                    "has_render": render_asset is not None,
                    "render_asset_id": render_asset.id if render_asset else None,
                    "has_recording": rec_asset is not None,
                    "duration_s": round(render_asset.duration_s, 1)
                    if render_asset and render_asset.duration_s is not None
                    else None,
                    "latest_gate": {
                        "attempt": latest_gate.attempt,
                        "hook": latest_gate.hook,
                        "clarity": latest_gate.clarity,
                        "usefulness": latest_gate.usefulness,
                        "visual": latest_gate.visual,
                        "avg": _gate_avg(latest_gate),
                        "passed": latest_gate.passed,
                    }
                    if latest_gate
                    else None,
                    "posts": [
                        {"platform": p.platform, "status": p.status, "url": p.url, "verified": p.verified}
                        for p in posts
                    ],
                }
            )
            if len(items) >= limit:
                break
        return items

    def video_detail(self, video_id: int) -> dict[str, Any] | None:
        with self.repo.session() as s:
            video = s.get(Video, video_id)
            if video is None:
                return None
            idea = s.get(Idea, video.idea_id)
            gates = list(
                s.scalars(select(GateScore).where(GateScore.video_id == video_id).order_by(GateScore.id.asc()))
            )
            history = list(
                s.scalars(select(StateChange).where(StateChange.video_id == video_id).order_by(StateChange.id.asc()))
            )
            assets = list(s.scalars(select(Asset).where(Asset.video_id == video_id).order_by(Asset.id.asc())))
            posts = list(s.scalars(select(Post).where(Post.video_id == video_id).order_by(Post.id.asc())))
            post_ids = [p.id for p in posts]
            stats_by_post: dict[int, list[Stat]] = {}
            if post_ids:
                for st in s.scalars(select(Stat).where(Stat.post_id.in_(post_ids))):
                    stats_by_post.setdefault(st.post_id, []).append(st)

        running = video.id == self.running_video_id()
        control = VideoControl(self.repo, self.settings.config).options(video, running=running)
        diagnosis = diagnose(video, gates, running=running, held=control["held"])
        asset_items: list[dict[str, Any]] = []
        work_root = self.settings.paths.work.resolve()
        for a in assets:
            p = Path(a.path)
            exists = p.exists() and p.is_file()
            size_bytes = p.stat().st_size if exists else 0
            in_work = False
            if exists:
                try:
                    p.resolve().relative_to(work_root)
                    in_work = True
                except ValueError:
                    in_work = False
            asset_items.append(
                {
                    "id": a.id,
                    "kind": a.kind,
                    "path": a.path,
                    "filename": p.name,
                    "exists": exists,
                    "size_bytes": size_bytes,
                    "duration_s": round(a.duration_s, 2) if a.duration_s is not None else None,
                    "meta": _safe_json(a.meta_json, {}),
                    "media_url": f"/media/{video.id}/{a.id}" if (exists and in_work) else None,
                }
            )

        return {
            "id": video.id,
            "idea": {
                "id": idea.id,
                "name": idea.name,
                "url": idea.url,
                "domain": idea.domain,
                "description": idea.description,
                "source": idea.source,
                "source_score": idea.source_score,
                "category": idea.category,
                "ai_score": idea.ai_score,
                "suggested_format": idea.suggested_format,
            }
            if idea
            else None,
            "state": video.state,
            "last_good_state": video.last_good_state,
            "format": video.format,
            "voice": video.voice,
            "attempts": video.attempts,
            "gate_attempts": video.gate_attempts,
            "feedback": video.feedback,
            "diagnosis": diagnosis.to_dict() if diagnosis else None,
            "running": running,
            "control": control,
            "reject_reason": video.reject_reason,
            "last_error": video.last_error,
            "slot_at": _iso(video.slot_at),
            "created_at": _iso(video.created_at),
            "updated_at": _iso(video.updated_at),
            "posted_at": _iso(video.posted_at),
            "cleaned": video.cleaned,
            "script": _safe_json(video.script_json, None),
            "tools": _safe_json(video.tools_json, []),
            "gate_scores": [
                {
                    "id": g.id,
                    "attempt": g.attempt,
                    "hook": g.hook,
                    "clarity": g.clarity,
                    "usefulness": g.usefulness,
                    "visual": g.visual,
                    "avg": _gate_avg(g),
                    "passed": g.passed,
                    "reasons": _safe_json(g.reasons_json, {}),
                    "created_at": _iso(g.created_at),
                }
                for g in gates
            ],
            "history": [
                {
                    "id": h.id,
                    "from_state": h.from_state,
                    "to_state": h.to_state,
                    "note": h.note,
                    "created_at": _iso(h.created_at),
                }
                for h in history
            ],
            "assets": asset_items,
            "posts": [
                {
                    "id": p.id,
                    "platform": p.platform,
                    "remote_id": p.remote_id,
                    "url": p.url,
                    "status": p.status,
                    "error": p.error,
                    "attempts": p.attempts,
                    "verified": p.verified,
                    "performance": p.performance,
                    "posted_at": _iso(p.posted_at),
                    "stats": [
                        {
                            "checkpoint": st.checkpoint,
                            "views": st.views,
                            "likes": st.likes,
                            "comments": st.comments,
                            "shares": st.shares,
                            "saves": st.saves,
                            "avg_view_pct": st.avg_view_pct,
                            "collected_at": _iso(st.collected_at),
                        }
                        for st in stats_by_post.get(p.id, [])
                    ],
                }
                for p in posts
            ],
        }

    # ------------------------------------------------------------------- ideas
    def list_ideas(
        self,
        *,
        status: str | None = None,
        source: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.repo.session() as s:
            stmt = select(Idea).order_by(Idea.id.desc())
            if status and status != "all":
                stmt = stmt.where(Idea.status == status)
            if source and source != "all":
                stmt = stmt.where(Idea.source == source)
            rows = list(s.scalars(stmt.limit(limit * 2 if query else limit)))

        q = (query or "").strip().lower()
        out: list[dict[str, Any]] = []
        for idea in rows:
            if q:
                hay = (
                    f"{idea.name} {idea.domain} {idea.description} {idea.category or ''} {idea.skip_reason or ''}"
                ).lower()
                if q not in hay:
                    continue
            out.append(
                {
                    "id": idea.id,
                    "name": idea.name,
                    "url": idea.url,
                    "domain": idea.domain,
                    "description": idea.description,
                    "source": idea.source,
                    "source_score": idea.source_score,
                    "category": idea.category,
                    "ai_score": idea.ai_score,
                    "suggested_format": idea.suggested_format,
                    "status": idea.status,
                    "skip_reason": idea.skip_reason,
                    "created_at": _iso(idea.created_at),
                }
            )
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------------- posts
    def list_posts(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.repo.session() as s:
            rows = list(
                s.execute(
                    select(Post, Video, Idea)
                    .join(Video, Video.id == Post.video_id)
                    .join(Idea, Idea.id == Video.idea_id)
                    .order_by(Post.posted_at.desc(), Post.id.desc())
                    .limit(limit)
                ).all()
            )
            post_ids = [p.id for p, _, _ in rows]
            stats_by_post: dict[int, list[Stat]] = {}
            if post_ids:
                for st in s.scalars(select(Stat).where(Stat.post_id.in_(post_ids))):
                    stats_by_post.setdefault(st.post_id, []).append(st)

        out: list[dict[str, Any]] = []
        for p, v, idea in rows:
            stats = stats_by_post.get(p.id, [])
            latest = sorted(stats, key=lambda st: st.collected_at)[-1] if stats else None
            out.append(
                {
                    "id": p.id,
                    "video_id": v.id,
                    "idea_name": idea.name,
                    "domain": idea.domain,
                    "format": v.format,
                    "platform": p.platform,
                    "status": p.status,
                    "url": p.url,
                    "verified": p.verified,
                    "error": p.error,
                    "performance": round(p.performance, 2) if p.performance is not None else None,
                    "posted_at": _iso(p.posted_at),
                    "latest_stat": {
                        "checkpoint": latest.checkpoint,
                        "views": latest.views,
                        "likes": latest.likes,
                        "comments": latest.comments,
                        "shares": latest.shares,
                        "saves": latest.saves,
                        "avg_view_pct": latest.avg_view_pct,
                    }
                    if latest
                    else None,
                }
            )
        return out

    # ------------------------------------------------------------ logs & files
    def recent_logs(
        self,
        *,
        limit: int = 200,
        level: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        log_dir = self.settings.paths.logs
        files = sorted(log_dir.glob("*.jsonl"), key=lambda p: p.name, reverse=True) if log_dir.exists() else []
        lvl = (level or "").upper()
        q = (query or "").strip().lower()
        entries: list[dict[str, Any]] = []

        for path in files[:5]:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        continue
                except json.JSONDecodeError:
                    item = {"ts": "", "level": "INFO", "msg": line}
                if lvl and lvl != "ALL" and str(item.get("level", "")).upper() != lvl:
                    continue
                if q and q not in json.dumps(item).lower():
                    continue
                item["_file"] = path.name
                entries.append(item)
                if len(entries) >= limit:
                    break
            if len(entries) >= limit:
                break

        return {"files": [f.name for f in files[:10]], "entries": entries}

    def list_reports(self) -> list[dict[str, Any]]:
        rep_dir = self.settings.paths.reports
        if not rep_dir.exists():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(rep_dir.glob("*.md"), key=lambda p: p.name, reverse=True)[:12]:
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out.append({"name": path.name, "content": content, "size_bytes": path.stat().st_size})
        return out

    def health_checks(self) -> list[dict[str, Any]]:
        checks = check_settings(self.settings)
        return [
            {
                "name": c.name,
                "ok": c.ok,
                "detail": c.detail,
                "fix": c.fix,
                "required": c.required,
            }
            for c in checks
        ]

    def safe_media_path(self, video_id: int, asset_id: int) -> Path | None:
        with self.repo.session() as s:
            asset = s.get(Asset, asset_id)
            if asset is None or asset.video_id != video_id:
                return None
        path = Path(asset.path).resolve()
        work_root = self.settings.paths.work.resolve()
        try:
            path.relative_to(work_root)
        except ValueError:
            return None
        return path if path.is_file() else None

    # ----------------------------------------------------------- admin actions
    def resume_publishing(self) -> dict[str, Any]:
        lifted = self.killswitch.resume()
        return {"ok": True, "lifted": lifted, "message": "Publishing resumed." if lifted else "Already running."}

    def pause_publishing(self, kind: str, reason: str) -> dict[str, Any]:
        clean_kind = kind if kind in {"manual", "policy", "account", "failures"} else "manual"
        clean_reason = reason.strip() or "Paused from admin dashboard"
        self.killswitch.pause(clean_kind, clean_reason)
        return {"ok": True, "message": f"Publishing paused ({clean_kind})."}

    def retry_problem(self, video_ids: list[int]) -> str | None:
        """Why these videos cannot be retried, or None if they can."""
        running_id = self.running_video_id()
        for video_id in video_ids:
            try:
                check_retryable(self.repo.get_video(video_id))
            except KeyError:
                return f"Video #{video_id} was not found."
            except NotRetryable as exc:
                return str(exc)
            if video_id == running_id:
                return f"Video #{video_id} is being produced right now."
        return None

    def cleanup_work(self) -> dict[str, Any]:
        cutoff = utcnow() - timedelta(days=WORK_RETENTION_DAYS)
        removed = 0
        for video in self.repo.videos_in([VideoState.POSTED, VideoState.REJECTED]):
            if video.cleaned:
                continue
            finished = video.posted_at or video.updated_at
            if finished and finished < cutoff:
                shutil.rmtree(self.settings.paths.work_dir(video.id), ignore_errors=True)
                self.repo.update_video(video.id, cleaned=True)
                removed += 1
        return {"ok": True, "removed": removed, "message": f"Removed {removed} expired work folder(s)."}

    def set_dry_run(self, enabled: bool) -> dict[str, Any]:
        """Safely toggle `dry_run` in config.yaml while preserving comments and formatting."""
        cfg_path = self.settings.paths.root / "config.yaml"
        if not cfg_path.exists():
            return {"ok": False, "error": f"Config file not found: {cfg_path}"}
        raw = cfg_path.read_text(encoding="utf-8")
        val = "true" if enabled else "false"
        pattern = re.compile(r"^(dry_run\s*:\s*)(true|false)(.*)$", re.MULTILINE | re.IGNORECASE)
        updated = pattern.sub(rf"\g<1>{val}\g<3>", raw, count=1) if pattern.search(raw) else f"dry_run: {val}\n{raw}"

        tmp = cfg_path.with_suffix(".yaml.tmp")
        tmp.write_text(updated, encoding="utf-8")
        try:
            new_cfg = load_app_config(tmp)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": f"Validation failed: {exc}"}
        tmp.replace(cfg_path)
        self.settings = Settings(config=new_cfg, secrets=self.settings.secrets, paths=self.settings.paths)
        mode_label = "Dry Run (safe testing)" if enabled else "LIVE Publishing"
        return {"ok": True, "dry_run": enabled, "message": f"Switched mode to {mode_label}."}

    def scheduler_status(self) -> dict[str, Any]:
        """Inspect Windows Task Scheduler jobs under \\ReelsBot\\ (fast, non-blocking)."""
        expected = ("produce", "publish-due", "collect-stats", "cleanup")
        if os.name != "nt":
            return {
                "supported": False,
                "installed_count": 0,
                "total": len(expected),
                "tasks": [{"name": n, "installed": False, "status": "N/A", "next_run": None} for n in expected],
                "install_command": "Use cron / systemd timers on Linux/macOS",
            }

        tasks: list[dict[str, Any]] = []
        installed_count = 0
        for name in expected:
            installed = False
            status = "Not installed"
            next_run: str | None = None
            try:
                proc = subprocess.run(
                    ["schtasks", "/Query", "/TN", f"\\ReelsBot\\{name}", "/FO", "LIST"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0:
                    installed = True
                    installed_count += 1
                    for line in proc.stdout.splitlines():
                        if ":" not in line:
                            continue
                        k, v = line.split(":", 1)
                        key = k.strip().lower()
                        val = v.strip()
                        if key == "status":
                            status = val
                        elif key == "next run time":
                            next_run = val
            except (OSError, subprocess.TimeoutExpired):
                status = "Unknown"
            tasks.append({"name": name, "installed": installed, "status": status, "next_run": next_run})

        return {
            "supported": True,
            "installed_count": installed_count,
            "total": len(expected),
            "tasks": tasks,
            "install_command": "powershell -ExecutionPolicy Bypass -File scripts\\install_tasks.ps1",
        }
