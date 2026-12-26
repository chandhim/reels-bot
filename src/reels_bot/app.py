"""High-level operations behind the CLI commands (section 8.3)."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from reels_bot.control import APPROVED_KEY, ControlError, VideoControl, request_stop, set_mark
from reels_bot.db.models import Video, VideoState
from reels_bot.interfaces import PublishError, PublishRequest
from reels_bot.ops.killswitch import KillSwitch
from reels_bot.ops.log import log_event
from reels_bot.ops.scheduler import effective_posts_per_day
from reels_bot.publish.common import youtube_title
from reels_bot.publishing import PublishService
from reels_bot.recovery import NotRetryable
from reels_bot.services import Services
from reels_bot.stages import Producer
from reels_bot.stats import learn
from reels_bot.stats.collect import collect_stats

WORK_RETENTION_DAYS = 7  # NFR-5
REPORT_EVERY_DAYS = 7


@dataclass(frozen=True)
class StatusReport:
    queue: list[Video]
    in_progress: list[Video]
    recent_posts: list[tuple[str, str, str, str]]
    paused: bool
    pause_reason: str
    usage: list[tuple[str, int, int]]
    recent_rejects: list[tuple[int, str]]


class App:
    def __init__(self, services: Services) -> None:
        self.s = services
        self.repo = services.repo
        self.cfg = services.settings.config
        self.killswitch = KillSwitch(self.repo, self.cfg.killswitch, services.alerter, services.now)
        self.producer = Producer(services, self.killswitch, self.posts_per_day())
        self.publisher = PublishService(services, self.producer, self.killswitch)

    def posts_per_day(self) -> int:
        first = self.repo.recent_posts(1_000_000)
        first_at = first[-1].posted_at if first else None
        return effective_posts_per_day(self.cfg.posts_per_day, self.killswitch.last_event_at(), first_at, self.s.now())

    # -------------------------------------------------------------- commands
    def produce(self, count: int | None = None) -> list[Video]:
        with self._run("Producing videos"):
            videos = self.producer.produce(count)
        self.daily_summary()
        return videos

    def retry(self, video_ids: list[int]) -> list[Video]:
        """Restart the given videos one after another; a video that cannot be retried is skipped."""
        done: list[Video] = []
        with self._run("Retrying " + ", ".join(f"#{i}" for i in video_ids)):
            for video_id in video_ids:
                if self.producer.halted():
                    break
                try:
                    done.append(self.producer.retry(video_id))
                except (KeyError, NotRetryable) as exc:
                    self.s.progress.echo(f"video {video_id}: skipped - {exc}")
        return done

    def make(self, idea_ids: list[int], fmt: str, voice: str | None = None) -> Video:
        """Make one video from the ideas, format and voice a person chose."""
        with self._run("Making a video from your idea"):
            return self.producer.make(idea_ids, fmt, voice)

    def publish(self, video_id: int) -> dict[str, str]:
        """Post one queued video now, whatever its slot."""
        video = VideoControl(self.repo, self.cfg).check_publishable(video_id)
        if self.killswitch.is_paused():
            raise ControlError("Publishing is paused. Resume it first.")
        set_mark(self.repo, APPROVED_KEY, video_id, True)
        return self.publisher.publish_now(video)

    @contextmanager
    def _run(self, title: str) -> Iterator[None]:
        """Publish live progress for the length of a production run."""
        request_stop(self.repo, False)
        self.s.progress.start_run(title)
        error: str | None = None
        try:
            yield
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:1000]
            raise
        finally:
            self.s.progress.finish_run(error)

    def publish_due(self) -> Video | None:
        return self.publisher.publish_due()

    def run_once(self, publish_now: bool) -> tuple[Video | None, dict[str, str]]:
        """Make one video and (optionally) post it straight away (first live test, AT-7)."""
        with self._run("Producing one video"):
            videos = self.producer.produce(count=1)
        queued = [v for v in videos if v.state == VideoState.QUEUED.value]
        if not queued:
            return (videos[-1] if videos else None), {}
        video = queued[-1]
        if not publish_now:
            return video, {}
        return video, self.publisher.publish_now(video)

    def publish_sample(self, path: Path, title: str, description: str) -> dict[str, str]:
        """Post an existing MP4 to every enabled platform: proves auto-posting before the rest is built."""
        if self.cfg.dry_run:
            return {p: "dry_run" for p in self.cfg.platforms.enabled_names()}
        idea = self.repo.add_idea(
            name="sample",
            url="https://example.com",
            domain=f"sample-{path.stem}",
            source="manual",
            source_score=0,
            status="selected",
        )
        video = self.repo.create_video(idea.id, "tool_spotlight")
        self.repo.add_asset(video.id, "render", path.resolve(), None, {"sample": True})
        results: dict[str, str] = {}
        for platform in self.cfg.platforms.enabled_names():
            publisher = self.s.publishers[platform]
            request = PublishRequest(
                video.id,
                path.resolve(),
                youtube_title(title) if platform == "youtube" else title,
                f"{description}\n\nutm_content={video.id}",
                [],
                self.cfg.ai_label.synthetic_voice_counts_as_ai,
                "",
            )
            self.repo.upsert_post(video.id, platform, status="uploading", attempts=1)
            try:
                result = publisher.publish(request)
            except PublishError as exc:
                self.repo.upsert_post(video.id, platform, status="failed", error=str(exc)[:500])
                results[platform] = f"failed: {exc}"
                continue
            self.repo.upsert_post(
                video.id,
                platform,
                status="posted",
                remote_id=result.remote_id,
                url=result.url,
                posted_at=self.s.now(),
            )
            results[platform] = result.url
        self.repo.transition(video.id, VideoState.POSTED, "sample upload", posted_at=self.s.now())
        return results

    def collect_stats(self) -> int:
        count = collect_stats(self.repo, self.s.stats_sources, self.s.now())
        learn.update_performance(self.repo)
        self.killswitch.check_views_drop(self.s.now())
        last = self.repo.kv_get("last_report_at")
        now = self.s.now()
        if last is None or now - datetime.fromisoformat(last) >= timedelta(days=REPORT_EVERY_DAYS):
            path = learn.weekly_report(self.repo, self.s.settings.paths.reports, now)
            self.repo.kv_set("last_report_at", now.isoformat())
            log_event("weekly_report", path=str(path))
        return count

    def resume(self) -> bool:
        return self.killswitch.resume()

    def cleanup(self) -> int:
        """NFR-5: delete work/<video_id>/ 7 days after posting (and for rejected videos)."""
        cutoff = self.s.now() - timedelta(days=WORK_RETENTION_DAYS)
        removed = 0
        for video in self.repo.videos_in([VideoState.POSTED, VideoState.REJECTED]):
            if video.cleaned:
                continue
            finished = video.posted_at or video.updated_at
            if finished and finished < cutoff:
                shutil.rmtree(self.s.settings.paths.work_dir(video.id), ignore_errors=True)
                self.repo.update_video(video.id, cleaned=True)
                removed += 1
        return removed

    def daily_summary(self) -> str:
        """FR-ALERT-2: posts made, rejects, pause status."""
        since = self.s.now() - timedelta(days=1)
        posts = [p for p in self.repo.recent_posts(100) if p.posted_at and p.posted_at >= since]
        rejects = [v for v in self.repo.recent_videos(100, [VideoState.REJECTED.value]) if v.updated_at >= since]
        state = self.killswitch.state()
        lines = [
            "reels-bot daily summary",
            f"Posts in the last 24h: {len(posts)}",
            *[f"  {p.platform}: {p.url or 'uploaded by hand'}" for p in posts],
            f"Rejected videos: {len(rejects)}",
            *[f"  #{v.id}: {(v.reject_reason or '')[:120]}" for v in rejects],
            f"Queue: {self.producer.queued_count()} video(s)",
            f"Publishing: {'PAUSED - ' + state.reason if state.paused else 'running'}",
        ]
        text = "\n".join(lines)
        self.s.alerter.send(text)
        return text

    def status(self) -> StatusReport:
        """FR-LOG-3 / NFR-12."""
        state = self.killswitch.state()
        posts = [
            (
                p.posted_at.strftime("%Y-%m-%d %H:%M") if p.posted_at else "",
                p.platform,
                str(p.video_id),
                p.url or "",
            )
            for p in self.repo.recent_posts(10)
        ]
        in_progress = self.repo.videos_in(
            [
                VideoState.IDEA_SELECTED,
                VideoState.SCRIPTED,
                VideoState.RECORDED,
                VideoState.VOICED,
                VideoState.BROLL_READY,
                VideoState.RENDERED,
                VideoState.CHECKED,
                VideoState.FAILED,
            ]
        )
        rejects = [(v.id, v.reject_reason or "") for v in self.repo.recent_videos(5, [VideoState.REJECTED.value])]
        return StatusReport(
            queue=self.repo.videos_in([VideoState.QUEUED]),
            in_progress=in_progress,
            recent_posts=posts,
            paused=state.paused,
            pause_reason=f"{state.kind}: {state.reason}" if state.paused else "",
            usage=[(u.service, u.calls, u.errors) for u in self.repo.usage_for_day()],
            recent_rejects=rejects,
        )
