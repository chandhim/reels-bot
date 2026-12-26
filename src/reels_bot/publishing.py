"""Publishing: due slots, idempotent uploads, retries, status checks (FR-PUB-*, FR-SCH-2..3, FR-KILL-1)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from reels_bot.control import APPROVED_KEY, marked
from reels_bot.db.models import Post, Video, VideoState
from reels_bot.http import MAX_RETRIES, backoff_delay
from reels_bot.interfaces import Publisher, PublishError, PublishRequest, PublishResult, ThumbnailPublisher
from reels_bot.ops.killswitch import KillSwitch
from reels_bot.ops.log import log_event
from reels_bot.ops.scheduler import next_free_slot
from reels_bot.publish.common import youtube_title
from reels_bot.services import Services
from reels_bot.stages import Producer

RETRY_KINDS = {"temporary", "quota"}
UNCLEAR_KINDS = {"temporary", "permanent"}  # the video may have arrived all the same
MAX_PLATFORM_ATTEMPTS = 3
ARRIVAL_WAIT_S = 15.0  # a new upload is not listed at once; looking too early would post it twice
VERIFY_WINDOW_H = 48
PROCESSING_POLLS = 12  # wait up to 3 minutes for a new upload to be processed
PROCESSING_POLL_S = 15.0


class PublishService:
    def __init__(
        self,
        services: Services,
        producer: Producer,
        killswitch: KillSwitch,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.s = services
        self.cfg = services.settings.config
        self.repo = services.repo
        self.producer = producer
        self.killswitch = killswitch
        self.sleep = sleep

    def request_for(self, video: Video, platform: str) -> PublishRequest:
        script = self.producer.script_of(video)
        render = self.repo.assets(video.id, "render")[-1]
        title = youtube_title(script.title) if platform == "youtube" else script.title
        links = self.producer.links_for(video)
        tags = [t.lstrip("#") for t in self.producer.hashtags_for(video)]
        return PublishRequest(
            video_id=video.id,
            path=Path(render.path),
            title=title,
            description=self.producer.caption_for(video),
            tags=list(dict.fromkeys(tags + self.producer.brands_of(video))),
            ai_label=self.cfg.ai_label.synthetic_voice_counts_as_ai,
            link=links[0] if links else "",
            thumbnail=self._thumbnail(video.id),
        )

    def _thumbnail(self, video_id: int) -> Path | None:
        assets = self.repo.assets(video_id, "thumbnail")
        path = Path(assets[-1].path) if assets else None
        return path if path is not None and path.is_file() else None

    def _processed(self, post: Post, publisher: Publisher) -> None:
        """The upload is live: give it its cover and note it. Left unnoted after a passing problem, to try again."""
        if self._set_thumbnail(post, publisher):
            self.repo.update_post(post.id, verified=True)

    def _set_thumbnail(self, post: Post, publisher: Publisher) -> bool:
        """False when a later try may work. The post is already out, so nothing here may raise."""
        path = self._thumbnail(post.video_id)
        if path is None or not post.remote_id or not isinstance(publisher, ThumbnailPublisher):
            return True
        try:
            publisher.set_thumbnail(post.remote_id, path)
        except Exception as exc:
            kind = exc.kind if isinstance(exc, PublishError) else "temporary"
            log_event("thumbnail_refused", logging.WARNING, video_id=post.video_id, kind=kind, error=str(exc)[:300])
            return kind not in RETRY_KINDS
        log_event("thumbnail_set", video_id=post.video_id, platform=post.platform)
        return True

    # ------------------------------------------------------------ status checks
    def verify_recent(self) -> None:
        """FR-PUB-YT-5: after upload, a rejected or failed upload status triggers the kill switch."""
        since = self.s.now() - timedelta(hours=VERIFY_WINDOW_H)
        for post in self.repo.recent_posts(50):
            if post.verified or not post.remote_id or not post.posted_at or post.posted_at < since:
                continue
            publisher = self.s.publishers.get(post.platform)
            if publisher is None:
                continue
            try:
                status = publisher.status(post.remote_id)
            except Exception as exc:  # checked again on the next run; must not hold up what is due now
                log_event("status_check_failed", post_id=post.id, error=str(exc)[:300])
                continue
            if status.state == "ok":
                self._processed(post, publisher)
            elif status.state in {"rejected", "failed"}:
                self.repo.update_post(post.id, verified=True, error=f"{status.state}: {status.reason}")
                self.killswitch.pause("policy", f"{post.platform} {status.state} the upload: {status.reason}")

    # ------------------------------------------------------------ publishing
    def _publish_with_retry(self, publisher: Publisher, request: PublishRequest, look_first: bool) -> PublishResult:
        """FR-PUB-YT-4: quota, 429, 5xx and dropped connections retried with exponential backoff up to 3 times.

        An error does not prove the video never arrived, so every further try looks for it first (AT-2).
        """
        attempt = 0
        while True:
            try:
                found = self._look(publisher, request) if look_first else None
                return found or publisher.publish(request)
            except Exception as exc:
                error = exc if isinstance(exc, PublishError) else self._unexpected(request, exc)
                if error.kind not in RETRY_KINDS or attempt >= MAX_RETRIES:
                    arrived = self._last_look(publisher, request) if error.kind in UNCLEAR_KINDS else None
                    if arrived:
                        return arrived
                    raise error from exc
            self.sleep(backoff_delay(attempt, base=5.0))
            attempt += 1
            look_first = True

    @staticmethod
    def _unexpected(request: PublishRequest, exc: Exception) -> PublishError:
        """Mostly a dropped connection. It must count as a failed try, or this video would block the queue."""
        log_event(
            "publish_error", logging.WARNING, video_id=request.video_id, error=f"{type(exc).__name__}: {exc}"[:300]
        )
        return PublishError(f"upload interrupted: {type(exc).__name__}", kind="temporary")

    def _last_look(self, publisher: Publisher, request: PublishRequest) -> PublishResult | None:
        """Before giving up: a video that is live must not be recorded as failed."""
        try:
            return self._look(publisher, request)
        except Exception as exc:
            log_event("last_look_failed", logging.WARNING, video_id=request.video_id, error=type(exc).__name__)
            return None

    def _look(self, publisher: Publisher, request: PublishRequest) -> PublishResult | None:
        """This video on the platform. One that belongs to another post is not it, whatever number it carries."""
        self.sleep(ARRIVAL_WAIT_S)
        found = publisher.find_existing(request)
        if found is None:
            return None
        posts = self.repo.recent_posts(1_000_000, platform=publisher.platform)
        if any(p.remote_id == found.remote_id and p.video_id != request.video_id for p in posts):
            return None
        log_event("publish_found_existing", video_id=request.video_id, url=found.url)
        return found

    def publish_to(self, video: Video, platform: str, publisher: Publisher) -> str:
        """Upload once per (video, platform). Returns posted | failed | skipped."""
        post = self.repo.get_post(video.id, platform)
        if post is not None and post.status == "posted":
            return "posted"  # FR-PUB-YT-3: never upload the same render twice
        attempts = (post.attempts if post else 0) + 1
        try:
            request = self.request_for(video, platform)
        except Exception as exc:  # its files or script are damaged; it must not hold up the queue
            log_event("publish_not_ready", logging.ERROR, video_id=video.id, error=f"{type(exc).__name__}: {exc}"[:300])
            error = f"not ready to post: {type(exc).__name__}"
            self.repo.upsert_post(video.id, platform, status="failed", attempts=attempts, error=error)
            return "failed"
        self.repo.upsert_post(video.id, platform, status="uploading", attempts=attempts, error=None)
        try:
            result = self._publish_with_retry(publisher, request, look_first=post is not None)
        except PublishError as exc:
            status = "skipped" if exc.kind == "limit" else "failed"
            self.repo.upsert_post(video.id, platform, status=status, error=f"{exc.kind}: {exc}"[:1000])
            log_event("publish_failed", video_id=video.id, platform=platform, kind=exc.kind, error=str(exc)[:300])
            if status == "failed":
                self.killswitch.on_publish_error(platform, exc.kind, str(exc))
                self.killswitch.check_consecutive_failures()
            return status
        self._mark_posted(video, platform, result)
        self._check_status(platform, publisher, result.remote_id)
        return "posted"

    def _mark_posted(self, video: Video, platform: str, result: PublishResult) -> None:
        self.repo.upsert_post(
            video.id,
            platform,
            status="posted",
            remote_id=result.remote_id,
            url=result.url,
            posted_at=self.s.now(),
            error=None,
        )
        log_event("published", video_id=video.id, platform=platform, url=result.url)

    def _check_status(self, platform: str, publisher: Publisher, remote_id: str) -> None:
        try:
            status = publisher.status(remote_id)
            for _ in range(PROCESSING_POLLS):
                if status.state != "processing":
                    break
                self.sleep(PROCESSING_POLL_S)
                status = publisher.status(remote_id)
        except Exception as exc:  # the upload succeeded; verify_recent checks it again
            log_event("status_check_failed", platform=platform, error=str(exc)[:300])
            return
        post = next((p for p in self.repo.recent_posts(20, platform=platform) if p.remote_id == remote_id), None)
        if status.state in {"rejected", "failed"}:
            if post:
                self.repo.update_post(post.id, verified=True, error=f"{status.state}: {status.reason}")
            self.killswitch.pause("policy", f"{platform} {status.state} the upload: {status.reason}")
        elif status.state == "ok" and post:
            self._processed(post, publisher)

    def publish_video(self, video: Video) -> dict[str, str]:
        results: dict[str, str] = {}
        for platform in self.cfg.platforms.enabled_names():
            publisher = self.s.publishers.get(platform)
            if publisher is None:
                results[platform] = "failed"
                continue
            if self.killswitch.is_paused():
                results[platform] = "paused"
                break
            results[platform] = self.publish_to(video, platform, publisher)
        self._settle(video, results)
        return results

    def _settle(self, video: Video, results: dict[str, str]) -> None:
        enabled = self.cfg.platforms.enabled_names()
        posted = [p for p in enabled if results.get(p) == "posted"]
        if len(posted) == len(enabled):
            self.repo.transition(video.id, VideoState.POSTED, posted_at=self.s.now())
            return
        exhausted = [
            p
            for p in enabled
            if p not in posted
            and (post := self.repo.get_post(video.id, p)) is not None
            and post.attempts >= MAX_PLATFORM_ATTEMPTS
        ]
        if posted and len(posted) + len(exhausted) == len(enabled):
            self.repo.transition(
                video.id, VideoState.POSTED, f"gave up on {', '.join(exhausted)}", posted_at=self.s.now()
            )
            return
        if not posted and len(exhausted) == len(enabled):
            self.repo.transition(
                video.id,
                VideoState.REJECTED,
                "publishing failed 3 times",
                reject_reason="publishing failed 3 times on every platform",
            )
            return
        self._reschedule(video)  # try again at the next slot

    def _reschedule(self, video: Video) -> None:
        taken = {v.slot_at for v in self.repo.videos_in([VideoState.QUEUED]) if v.slot_at and v.id != video.id}
        slot = next_free_slot(
            self.s.now(), taken, self.cfg.slots, self.cfg.audience_timezone, self.producer.posts_per_day
        )
        self.repo.update_video(video.id, slot_at=slot)
        log_event("rescheduled", video_id=video.id, slot_at=slot.isoformat())

    def publish_due(self) -> Video | None:
        """FR-SCH-2/3: post at most one due video per run; later overdue videos move to future slots."""
        self.verify_recent()
        if self.killswitch.is_paused():
            log_event("publish_skipped_paused")
            return None
        now = self.s.now()
        queued = self.repo.videos_in([VideoState.QUEUED])
        if self.cfg.require_approval:
            approved = marked(self.repo, APPROVED_KEY)
            queued = [v for v in queued if v.id in approved]
        due = sorted(
            (v for v in queued if v.slot_at and v.slot_at <= now),
            key=lambda v: v.slot_at or now,
        )
        if not due:
            return None
        video, overdue = due[0], due[1:]
        for late in overdue:
            self._reschedule(late)
        if self.cfg.dry_run:
            log_event("dry_run_skip_publish", video_id=video.id)
            return video
        self.publish_video(video)
        return self.repo.get_video(video.id)

    def publish_now(self, video: Video) -> dict[str, str]:
        if self.cfg.dry_run:
            log_event("dry_run_skip_publish", video_id=video.id)
            return {p: "dry_run" for p in self.cfg.platforms.enabled_names()}
        return self.publish_video(video)
