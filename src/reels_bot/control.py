"""Manual control over single videos and ideas: the decisions a person makes from Studio or the command line."""

from __future__ import annotations

import json
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import ValidationError

from reels_bot.config import AppConfig
from reels_bot.db.models import Idea, Video, VideoState, utcnow
from reels_bot.db.repo import Repo
from reels_bot.formats import FORMATS
from reels_bot.ideas.sources import domain_of
from reels_bot.ops.scheduler import next_free_slot
from reels_bot.recovery import DISCARDED, files_ready
from reels_bot.script.writer import Script, ToolPage, find_banned, validate_script

APPROVED_KEY = "approved_videos"  # queued videos a person said yes to
HELD_KEY = "held_scripts"  # scripts waiting for a person before filming
OWN_SCRIPT_KEY = "own_scripts"  # scripts edited by hand; the quality gate must not rewrite them
STOP_KEY = "stop_after_video"
MAX_NOTE_CHARS = 1000

# Step to run first -> the state a video is in just before it.
STEPS: dict[str, tuple[VideoState, str]] = {
    "script": (VideoState.IDEA_SELECTED, "Script (write a new one)"),
    "record": (VideoState.SCRIPTED, "Recording"),
    "voice": (VideoState.RECORDED, "Voice"),
    "broll": (VideoState.VOICED, "Stock clips"),
    "render": (VideoState.BROLL_READY, "Render"),
    "review": (VideoState.RENDERED, "Quality review"),
}
_UPLOAD_STARTED = {"posted", "uploading"}


class ControlError(ValueError):
    """The action does not fit the video or the input; the message is shown to the user."""


# ---------------------------------------------------------------------- marks


def marked(repo: Repo, key: str) -> set[int]:
    """Ids of the videos that carry a mark such as APPROVED_KEY."""
    return {int(i) for i in repo.kv_get(key, [])}


def set_mark(repo: Repo, key: str, video_id: int, on: bool) -> None:
    ids = marked(repo, key)
    if (video_id in ids) != on:
        repo.kv_set(key, sorted(ids | {video_id} if on else ids - {video_id}))


def request_stop(repo: Repo, on: bool) -> None:
    repo.kv_set(STOP_KEY, on)


def stop_requested(repo: Repo) -> bool:
    return bool(repo.kv_get(STOP_KEY, False))


# ---------------------------------------------------------------- script edits


def _changed_step(old: Script, new: Script) -> str | None:
    """The first step that has to run again for an edited script; None when only the post text changed."""
    spoken = old.segments() != new.segments()
    targets = [(p.scroll_target, p.tool_index) for p in old.points] != [
        (p.scroll_target, p.tool_index) for p in new.points
    ]
    if spoken or targets:
        return "record"  # sections are filmed for as long as their narration takes
    if old.broll_queries != new.broll_queries:
        return "broll"
    if old.thumbnail_text != new.thumbnail_text or [p.on_screen_text for p in old.points] != [
        p.on_screen_text for p in new.points
    ]:
        return "render"
    return None


def _script_error(loc: tuple[int | str, ...], msg: str) -> str:
    """("points", 0, "narration") -> "Point 1 narration: ..."."""
    if loc[0] == "products":
        return f"Introduced at the end, {'what it is' if loc[-1] == 'summary' else 'product name'}: {msg}"
    point = f"Point {loc[1] + 1} " if len(loc) > 1 and isinstance(loc[1], int) and loc[0] == "points" else ""
    text = msg.removeprefix("Value error, ")
    field = str(loc[-1])
    return point + (text if text.startswith(field) else f"{field}: {text}").replace("_", " ")


def _parse_script(old: Script, edits: dict[str, Any]) -> Script:
    base = old.model_dump()
    points = edits.get("points", base["points"])
    if not isinstance(points, list) or len(points) != len(base["points"]):
        raise ControlError(f"A script has exactly {len(base['points'])} points.")
    if not all(isinstance(p, dict) for p in points):
        raise ControlError("Each point must be an object.")
    merged = [{**was, **now, "tool_index": was["tool_index"]} for was, now in zip(base["points"], points, strict=True)]
    try:
        return Script.model_validate({**base, **edits, "points": merged, "format": base["format"]})
    except ValidationError as exc:
        raise ControlError("; ".join(_script_error(e["loc"], e["msg"]) for e in exc.errors())) from exc


class VideoControl:
    def __init__(self, repo: Repo, config: AppConfig) -> None:
        self.repo = repo
        self.config = config

    # ------------------------------------------------------------------ checks
    def _get(self, video_id: int, running_id: int | None) -> Video:
        try:
            video = self.repo.get_video(video_id)
        except KeyError as exc:
            raise ControlError(f"Video #{video_id} was not found.") from exc
        if video_id == running_id:
            raise ControlError(f"Video #{video_id} is being produced right now. Stop the run first.")
        if video.state == VideoState.POSTED.value:
            raise ControlError(f"Video #{video_id} is already posted.")
        return video

    def _check_not_uploaded(self, video: Video) -> None:
        started = [p.platform for p in self.repo.posts_for_video(video.id) if p.status in _UPLOAD_STARTED]
        if started:
            raise ControlError(f"Video #{video.id} was already sent to {', '.join(started)}, so it cannot be changed.")

    def _step_ready(self, video: Video, step: str) -> bool:
        state, _ = STEPS[step]
        return step == "script" or (bool(video.script_json) and files_ready(self.repo, video, state.value))

    def _can_queue(self, video: Video) -> bool:
        """A finished video that only the score, or you, turned down. Technical failures stay out."""
        if video.state != VideoState.REJECTED.value:
            return False
        finished = video.last_good_state in (VideoState.CHECKED.value, VideoState.QUEUED.value)
        renders = self.repo.assets(video.id, "render")
        has_file = bool(renders) and Path(renders[-1].path).is_file()
        return has_file and (finished or "score gate" in (video.reject_reason or ""))

    def options(self, video: Video, *, running: bool = False) -> dict[str, Any]:
        """What can be done with this video now, for the controls in Studio."""
        editable = not running and video.state != VideoState.POSTED.value
        return {
            "editable": editable,
            "queued": editable and video.state == VideoState.QUEUED.value,
            "can_queue": editable and self._can_queue(video),
            "approved": video.id in marked(self.repo, APPROVED_KEY),
            "held": video.id in marked(self.repo, HELD_KEY),
            "discarded": (video.reject_reason or "").startswith(DISCARDED),
            "steps": [
                {"key": key, "label": label, "ready": self._step_ready(video, key)} for key, (_, label) in STEPS.items()
            ]
            if editable
            else [],
        }

    # ----------------------------------------------------------------- actions
    def restart(
        self,
        video_id: int,
        step: str,
        *,
        voice: str | None = None,
        note: str | None = None,
        running_id: int | None = None,
    ) -> Video:
        """Move a video back to just before `step`; the next retry or produce run continues from there."""
        if step not in STEPS:
            raise ControlError(f"Unknown step {step!r}.")
        video = self._get(video_id, running_id)
        self._check_not_uploaded(video)
        if not self._step_ready(video, step):
            raise ControlError("The files from the earlier steps are gone. Choose an earlier step.")
        fields: dict[str, Any] = {}
        if voice:
            if voice not in self.config.voice.voices:
                raise ControlError(f"Voice {voice!r} is not in the settings.")
            if step not in ("script", "record", "voice"):
                raise ControlError("A new voice needs a rebuild from the voice step or earlier.")
            fields["voice"] = voice
        if step == "script":
            fields["feedback"] = (note or "").strip()[:MAX_NOTE_CHARS] or None
            tools = [{**tool, "page_text": ""} for tool in json.loads(video.tools_json or "[]")]
            fields["tools_json"] = json.dumps(tools)
        return self._rewind(video_id, step, f"rebuild from {step}", fields)

    def _rewind(self, video_id: int, step: str, reason: str, fields: dict[str, Any]) -> Video:
        set_mark(self.repo, APPROVED_KEY, video_id, False)
        if step != "record":
            set_mark(self.repo, HELD_KEY, video_id, False)
        if step == "script":
            set_mark(self.repo, OWN_SCRIPT_KEY, video_id, False)
        return self.repo.transition(
            video_id,
            STEPS[step][0],
            reason,
            attempts=0,
            gate_attempts=0,
            last_error=None,
            reject_reason=None,
            slot_at=None,
            cleaned=False,
            **fields,
        )

    def save_script(self, video_id: int, edits: dict[str, Any], *, running_id: int | None = None) -> str | None:
        """Store an edited script. Returns the step the video was moved back to, or None if it is still usable."""
        video = self._get(video_id, running_id)
        self._check_not_uploaded(video)
        if not video.script_json:
            raise ControlError("This video has no script yet.")
        old = Script.model_validate_json(video.script_json)
        new = _parse_script(old, edits)
        step = _changed_step(old, new)
        problems = self._script_problems(video, new) if step else self._banned(new)
        if problems:
            raise ControlError("; ".join(problems))
        fields = {"script_json": new.model_dump_json()}
        set_mark(self.repo, OWN_SCRIPT_KEY, video_id, True)
        if step is None:
            self.repo.update_video(video_id, **fields)
            return None
        while not self._step_ready(video, step):
            step = "record"
        self._rewind(video_id, step, "script edited", fields)
        return step

    def _banned(self, script: Script) -> list[str]:
        hits = find_banned(f"{script.title} {script.caption}", self.config.quality.banned_words)
        return [f"banned words used: {', '.join(hits)}"] if hits else []

    def _script_problems(self, video: Video, script: Script) -> list[str]:
        tools = json.loads(video.tools_json or "[]")
        pages = [ToolPage(t["idea_id"], t["name"], t["url"], t["domain"], t.get("page_text", "")) for t in tools]
        problems = validate_script(script, pages, self.config.quality.banned_words, video.format)
        if all(p.page_text for p in pages):
            return problems
        return [p for p in problems if "copied exactly" not in p]  # the page text was cleared for a rewrite

    def queue_anyway(self, video_id: int, posts_per_day: int, *, running_id: int | None = None) -> datetime:
        """Overrule the quality score and give the video the next free slot."""
        video = self._get(video_id, running_id)
        if not self._can_queue(video):
            raise ControlError("Only a finished video that was turned down for its score can be queued as it is.")
        slot = next_free_slot(
            utcnow(), self._taken(video_id), self.config.slots, self.config.audience_timezone, posts_per_day
        )
        self.repo.transition(
            video_id, VideoState.QUEUED, "accepted by you", slot_at=slot, reject_reason=None, last_error=None
        )
        set_mark(self.repo, APPROVED_KEY, video_id, True)
        return slot

    def _taken(self, video_id: int) -> set[datetime]:
        return {v.slot_at for v in self.repo.videos_in([VideoState.QUEUED]) if v.slot_at and v.id != video_id}

    def _get_queued(self, video_id: int, running_id: int | None) -> Video:
        video = self._get(video_id, running_id)
        if video.state != VideoState.QUEUED.value:
            raise ControlError(f"Video #{video_id} is not in the queue.")
        return video

    def approve(self, video_id: int, approved: bool, *, running_id: int | None = None) -> None:
        self._get_queued(video_id, running_id)
        set_mark(self.repo, APPROVED_KEY, video_id, approved)

    def set_slot(self, video_id: int, slot: datetime, *, running_id: int | None = None) -> None:
        """`slot` is naive UTC, like every stored time."""
        self._get_queued(video_id, running_id)
        if slot <= utcnow():
            raise ControlError("Choose a time in the future, or use Post now.")
        if slot in self._taken(video_id):
            raise ControlError("Another video already has that time.")
        self.repo.update_video(video_id, slot_at=slot)

    def check_publishable(self, video_id: int, *, running_id: int | None = None) -> Video:
        return self._get_queued(video_id, running_id)

    def discard(self, video_id: int, reason: str = "", *, running_id: int | None = None) -> None:
        """Take a video out of the process for good, keeping the reason it already had."""
        video = self._get(video_id, running_id)
        if (video.reject_reason or "").startswith(DISCARDED):
            return
        if any(p.status == "uploading" for p in self.repo.posts_for_video(video_id)):
            raise ControlError(f"Video #{video_id} is being uploaded.")
        why = reason.strip()[:300] or video.reject_reason or video.last_error or ""
        for key in (APPROVED_KEY, HELD_KEY):
            set_mark(self.repo, key, video_id, False)
        self.repo.transition(
            video_id,
            VideoState.REJECTED,
            DISCARDED,
            reject_reason=f"{DISCARDED}: {why}"[:1000] if why else DISCARDED,
            slot_at=None,
        )


# ---------------------------------------------------------------------- ideas


def _public_url(raw: str) -> str:
    text = raw.strip()
    url = text if "://" in text else f"https://{text}"
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme not in ("http", "https") or "." not in host or any(c.isspace() for c in url):
        raise ControlError("Enter the address of a public website, for example https://example.com.")
    try:
        ip_address(host)
    except ValueError:
        return url[:500]
    raise ControlError("Enter a website name, not an IP address.")


def add_idea(repo: Repo, url: str, name: str = "", description: str = "") -> Idea:
    clean = _public_url(url)
    domain = domain_of(clean)
    known = [i for i in repo.ideas_with_status("new") if i.domain == domain]
    if known:
        raise ControlError(f"{domain} is already in the list as idea #{known[0].id}.")
    return repo.add_idea(
        name=name.strip()[:200] or domain,
        url=clean,
        domain=domain,
        description=description.strip()[:1000],
        source="manual",
        source_score=0,
    )


def set_idea_status(repo: Repo, idea_id: int, status: str) -> None:
    if status not in ("new", "skipped"):
        raise ControlError("status must be new or skipped")
    try:
        idea = repo.get_idea(idea_id)
    except KeyError as exc:
        raise ControlError(f"Idea #{idea_id} was not found.") from exc
    if idea.status == "selected":
        raise ControlError("This idea was already used for a video.")
    repo.update_idea(idea_id, status=status, skip_reason="skipped by you" if status == "skipped" else None)


def check_make(repo: Repo, idea_ids: list[int], fmt: str) -> None:
    """The ideas and format fit together; raises ControlError otherwise."""
    if fmt not in FORMATS:
        raise ControlError(f"Unknown format {fmt!r}.")
    need = FORMATS[fmt].tools
    if len(set(idea_ids)) != len(idea_ids) or len(idea_ids) != need:
        raise ControlError(f"This format needs {need} different idea{'s' if need > 1 else ''}.")
    for idea_id in idea_ids:
        try:
            repo.get_idea(idea_id)
        except KeyError as exc:
            raise ControlError(f"Idea #{idea_id} was not found.") from exc
