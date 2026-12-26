"""Production stages: idea -> script -> recording -> voice -> b-roll -> render -> checks -> queue (section 3.2)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from http import HTTPStatus
from pathlib import Path
from typing import Any

from reels_bot.broll.pexels import pick_clips
from reels_bot.captions.align import build_captions
from reels_bot.control import HELD_KEY, OWN_SCRIPT_KEY, check_make, marked, set_mark, stop_requested
from reels_bot.db.models import PIPELINE_ORDER, Video, VideoState
from reels_bot.formats import FORMATS, choose_format
from reels_bot.ideas.score import IdeaService, affiliate_for
from reels_bot.interfaces import (
    Action,
    Focus,
    PageBlocked,
    PageSnapshot,
    PointTiming,
    Stop,
    ToolNotShown,
    ToolTrial,
    Word,
)
from reels_bot.ops.killswitch import KillSwitch
from reels_bot.ops.log import QuotaExceeded, log_event
from reels_bot.ops.scheduler import next_free_slot
from reels_bot.publish.common import build_caption, with_utm
from reels_bot.publish.hashtags import brands, final_hashtags, with_products
from reels_bot.qa import checks
from reels_bot.qa.duplicates import RECENT_POSTED, is_duplicate, pack, unpack
from reels_bot.qa.factcheck import FactResult, check_facts, split_sentences, unsupported
from reels_bot.qa.gate import FRAME_COUNT, judge
from reels_bot.record.detect import blocked_reason
from reels_bot.record.links import find_help_links
from reels_bot.recovery import FAILED_3_TIMES, MAX_ATTEMPTS, reset_for_retry, resume_state
from reels_bot.render.remotion import MUSIC_LUFS, THUMBNAIL, build_props, composition_for, pick_music, write_props
from reels_bot.render.timeline import RecordingInfo, build_timeline
from reels_bot.script.writer import Script, ScriptRejected, ScriptWriter, ToolPage
from reels_bot.services import Services
from reels_bot.stats import learn
from reels_bot.voice.tts import SegmentTiming, make_voiceover, pick_voice

MAX_GATE_ATTEMPTS = 2  # FR-GATE-3
BROLL_MAX_S = 6.0
CAPTIONS_SHARE = 0.1  # part of the render stage spent timing captions
WORDS_PER_S = 2.7  # the voices speak 2.8 to 3.1 words a second
FILM_MARGIN_S = 0.8
MIN_TOOL_S = 7.0  # to type into a tool and read its result
MAX_TITLE_CHARS = 120
HELP_LINK_TRIES = 2  # documentation links opened to find one that works
SCOUTED_IDEAS = 6  # best ideas looked at for something to film in use
IDEAS_PER_SLOT = 4  # ideas tried per needed video before giving up for the day


class Reject(Exception):
    """The video must never be posted."""


def narration_seconds(text: str) -> float:
    """How long to film for a sentence, a little on the long side: the voice is made after the recording."""
    return round(len(text.split()) / WORDS_PER_S + FILM_MARGIN_S, 2)


def _trial_of(tool: dict[str, Any]) -> ToolTrial | None:
    """The tool that was tried for this product; videos made before this was added have none."""
    return ToolTrial(**tool["trial"]) if tool.get("trial") else None


class Producer:
    def __init__(self, services: Services, killswitch: KillSwitch, posts_per_day: int = 1) -> None:
        self.s = services
        self.cfg = services.settings.config
        self.paths = services.settings.paths
        self.repo = services.repo
        self.killswitch = killswitch
        self.posts_per_day = posts_per_day
        self.progress = services.progress
        self.out_of_quota = False  # a daily free limit ran out, so later calls would fail too
        self.scouted: dict[int, tuple[PageSnapshot, dict[str, Any] | None]] = {}  # pages already looked at, by idea
        self.writer = ScriptWriter(services.llm, self.cfg.gemini.text_model, self.cfg.quality.banned_words)
        self.stages: dict[str, Callable[[Video], VideoState]] = {
            VideoState.IDEA_SELECTED.value: self._script,
            VideoState.SCRIPTED.value: self._record,
            VideoState.RECORDED.value: self._voice,
            VideoState.VOICED.value: self._broll,
            VideoState.BROLL_READY.value: self._render,
            VideoState.RENDERED.value: self._check,
            VideoState.CHECKED.value: self._queue,
        }

    # ------------------------------------------------------------------ driving
    def advance(self, video_id: int) -> Video:
        """Run stages until the video is queued, rejected or failed. Safe to re-run (NFR-2)."""
        video = self.repo.get_video(video_id)
        set_mark(self.repo, HELD_KEY, video_id, False)  # continuing a held video approves its script
        while video.state in self.stages:
            stage = self.stages[video.state]
            self.progress.stage(video)
            try:
                next_state = stage(video)
            except QuotaExceeded as exc:
                video = self._park(video, exc)
            except Reject as exc:
                log_event("video_rejected", logging.WARNING, video_id=video.id, state=video.state, reason=str(exc))
                video = self.repo.transition(
                    video.id, VideoState.REJECTED, str(exc)[:500], reject_reason=str(exc)[:1000]
                )
            except Exception as exc:
                video = self._fail(video, exc)
            else:
                video = self.repo.transition(video.id, next_state)
                log_event("video_state", video_id=video.id, state=next_state.value)
                if next_state == VideoState.SCRIPTED and self.cfg.review_scripts:
                    set_mark(self.repo, HELD_KEY, video_id, True)
                    break
        self.progress.video_done(video)
        return video

    def halted(self) -> bool:
        """No more videos in this run: someone asked to stop, or a daily limit is used up."""
        return self.out_of_quota or stop_requested(self.repo)

    def _out_of_quota(self, exc: Exception) -> None:
        self.out_of_quota = True
        log_event("run_stopped_quota", logging.WARNING, error=str(exc)[:300])
        self.progress.note("A daily free limit is used up. The next run carries on from here.")

    def _park(self, video: Video, exc: Exception) -> Video:
        """Not the video's fault: keep its place without spending one of its attempts."""
        self._out_of_quota(exc)
        error = f"{type(exc).__name__}: {exc}"[:1000]
        return self.repo.transition(video.id, VideoState.FAILED, error[:500], last_error=error)

    def _fail(self, video: Video, exc: Exception) -> Video:
        attempts = video.attempts + 1
        error = f"{type(exc).__name__}: {exc}"[:1000]
        log_event("video_failed", logging.ERROR, video_id=video.id, state=video.state, attempts=attempts, error=error)
        if attempts >= MAX_ATTEMPTS:
            return self.repo.transition(
                video.id,
                VideoState.REJECTED,
                FAILED_3_TIMES,
                attempts=attempts,
                last_error=error,
                reject_reason=f"failed {attempts} times; last error: {error}",
            )
        return self.repo.transition(video.id, VideoState.FAILED, error[:500], attempts=attempts, last_error=error)

    def resume_unfinished(self) -> list[Video]:
        """Retry failed videos from their last finished state and continue interrupted ones."""
        out: list[Video] = []
        for video in self.repo.videos_in([VideoState.FAILED]):
            if self.halted():
                return out
            self.repo.transition(video.id, resume_state(self.repo, video), "retry")
            out.append(self.advance(video.id))
        in_progress = [s for s in PIPELINE_ORDER if s not in (VideoState.QUEUED, VideoState.POSTED)]
        held = marked(self.repo, HELD_KEY)
        for video in self.repo.videos_in(in_progress):
            if video.id in held:
                continue
            if self.halted():
                return out
            out.append(self.advance(video.id))
        return out

    def retry(self, video_id: int) -> Video:
        """Restart one failed, rejected or interrupted video and run it to the end."""
        return self.advance(reset_for_retry(self.repo, video_id).id)

    def make(self, idea_ids: list[int], fmt: str, voice: str | None = None) -> Video:
        """Make one video from ideas a person chose, skipping the automatic scoring and rotation."""
        check_make(self.repo, idea_ids, fmt)
        if voice and voice not in self.cfg.voice.voices:
            raise ValueError(f"voice {voice!r} is not in the settings")
        video = self._create_from(idea_ids, fmt)
        if voice:
            self.repo.update_video(video.id, voice=voice)
        return self.advance(video.id)

    def queued_count(self) -> int:
        return len(self.repo.videos_in([VideoState.QUEUED]))

    def target_new(self, requested: int | None = None) -> int:
        """FR-SCH-1: enough for the next day's slots plus one spare; FR-KILL-2: at most 5 queued while paused."""
        queued = self.queued_count()
        waiting = queued + len(marked(self.repo, HELD_KEY))
        need = requested if requested is not None else max(0, self.posts_per_day + 1 - waiting)
        if self.killswitch.is_paused():
            need = min(need, max(0, 5 - queued))
        return need

    def produce(self, count: int | None = None) -> list[Video]:
        self.out_of_quota = False
        results = self.resume_unfinished()
        need = self.target_new(count)
        if need <= 0 or self.halted():
            return results
        ideas = IdeaService(self.repo, self.cfg, self.s.llm, self.s.pages, learn.category_bonus(self.repo))
        fresh = self.repo.ideas_with_status("new")
        if not fresh:
            self.progress.note("Looking for new ideas")
            ideas.store(ideas.collect(self.s.sources))
            fresh = self.repo.ideas_with_status("new")
        self.progress.note(f"Scoring {len(fresh)} ideas")
        try:
            ranked = [r.idea_id for r in ideas.rank(fresh)]
        except QuotaExceeded as exc:
            self._out_of_quota(exc)
            return results
        ranked = self._usable_first(ranked, need)
        made = 0
        tries = 0
        while made < need and ranked and tries < need * IDEAS_PER_SLOT and not self.halted():
            tries += 1
            video = self._create_video(ranked)
            video = self.advance(video.id)
            results.append(video)
            if video.state == VideoState.QUEUED.value or video.id in marked(self.repo, HELD_KEY):
                made += 1
        log_event("produce_done", made=made, needed=need, tried=tries)
        return results

    def _usable_first(self, ranked: list[int], need: int) -> list[int]:
        """Put ideas whose tool works on camera first, then pages with a demo video: plain scrolling rarely passes."""
        self.scouted = {}
        if self.s.tools is None:
            return ranked
        usable: list[int] = []
        for idea_id in ranked[:SCOUTED_IDEAS]:
            if len(usable) >= need or self.halted():
                break
            idea = self.repo.get_idea(idea_id)
            self.progress.note(f"Checking what can be filmed on {idea.domain}")
            try:
                page = self.s.pages.load(idea.url)
            except Exception as exc:
                log_event("scouting_failed", logging.WARNING, idea_id=idea_id, error=str(exc)[:300])
                continue
            trial = self._tool_trial(page) if blocked_reason(page) is None else None
            self.scouted[idea_id] = (page, trial)
            if trial:
                usable.append(idea_id)
        log_event("ideas_scouted", looked_at=len(self.scouted), usable=usable)
        moving = [i for i, (page, _) in self.scouted.items() if i not in usable and "<video" in page.html]
        first = usable + moving
        return first + [i for i in ranked if i not in first]

    def _recent_formats(self) -> list[str]:
        """Formats of recent non-rejected videos, oldest first."""
        videos = [v for v in self.repo.recent_videos(20) if v.state != VideoState.REJECTED.value]
        return [v.format for v in reversed(videos)]

    def _create_video(self, ranked: list[int]) -> Video:
        """Take the best idea (and extra ideas for multi-tool formats); never repeat the last format."""
        lead = self.repo.get_idea(ranked[0])
        recent = self._recent_formats()
        looked = self.scouted.get(lead.id)
        usable = looked is not None and looked[1] is not None
        # Only a video about one tool has room to use it.
        alone: list[str] = [f for f in self.cfg.formats if FORMATS[f].tools == 1] if usable else []
        fmt = choose_format(
            lead.suggested_format, recent[-1] if recent else None, alone or list(self.cfg.formats), len(ranked), recent
        )
        chosen = ranked[: FORMATS[fmt].tools]
        del ranked[: len(chosen)]
        return self._create_from(chosen, fmt)

    def _create_from(self, chosen: list[int], fmt: str) -> Video:
        tools = []
        for idea_id in chosen:
            idea = self.repo.get_idea(idea_id)
            self.repo.update_idea(idea_id, status="selected")
            tools.append(
                {
                    "idea_id": idea.id,
                    "name": idea.name,
                    "url": idea.url,
                    "domain": idea.domain,
                    "page_text": "",
                }
            )
        video = self.repo.create_video(chosen[0], fmt)
        self.repo.update_video(video.id, tools_json=json.dumps(tools))
        log_event("video_created", video_id=video.id, format=fmt, tools=[t["domain"] for t in tools])
        return self.repo.get_video(video.id)

    # ------------------------------------------------------------------ helpers
    def work(self, video: Video) -> Path:
        path = self.paths.work_dir(video.id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def script_of(video: Video) -> Script:
        if not video.script_json:
            raise RuntimeError("video has no script")
        return Script.model_validate_json(video.script_json)

    @staticmethod
    def tools_of(video: Video) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = json.loads(video.tools_json or "[]")
        return tools

    def has_affiliate(self, video: Video) -> bool:
        return any(affiliate_for(t["domain"], self.cfg.affiliates) for t in self.tools_of(video))

    def named_tools(self, video: Video) -> list[dict[str, Any]]:
        return with_products(self.tools_of(video), self.script_of(video))

    def link_lines_for(self, video: Video) -> list[str]:
        """Links for the description, each with the product it belongs to: "Kyde: https://..."."""
        lines = []
        for tool, link in zip(self.named_tools(video), self.links_for(video), strict=False):
            lines.append(f"{tool['name']}: {link}")
            if extra := tool.get("help_link"):
                lines.append(f"{tool['name']} {extra['label']}: {extra['url']}")
        if self.cfg.link_in_bio_url:
            lines.append(with_utm(self.cfg.link_in_bio_url, video.id))
        return lines

    def links_for(self, video: Video) -> list[str]:
        links = []
        for tool in self.tools_of(video):
            url = affiliate_for(tool["domain"], self.cfg.affiliates) or tool["url"]
            links.append(with_utm(url, video.id))
        if self.cfg.link_in_bio_url:
            links.append(with_utm(self.cfg.link_in_bio_url, video.id))
        return links

    def brands_of(self, video: Video) -> list[str]:
        return brands(self.named_tools(video))

    def hashtags_for(self, video: Video) -> list[str]:
        return final_hashtags(self.script_of(video).hashtags, self.brands_of(video), self.cfg.channel_hashtags)

    def caption_for(self, video: Video) -> str:
        script = self.script_of(video)
        metas = [json.loads(a.meta_json) for a in self.repo.assets(video.id, "broll")]
        credits = [(str(m.get("creator", "")), str(m.get("source", "pexels"))) for m in metas]
        return build_caption(
            script.caption,
            self.hashtags_for(video),
            self.link_lines_for(video),
            self.has_affiliate(video),
            [c for c in credits if c[0]],
        )

    # ------------------------------------------------------------------ stages
    def _load_pages(self, video: Video) -> list[ToolPage]:
        tools = self.tools_of(video)
        for tool in tools:
            if tool.get("page_text"):
                continue
            looked = self.scouted.pop(tool["idea_id"], None)
            snapshot = looked[0] if looked else self.s.pages.load(tool["url"])
            reason = blocked_reason(snapshot)
            if reason:
                raise Reject(f"{tool['domain']}: {reason}")
            tool["page_text"] = snapshot.text
            tool["help_link"] = self._help_link(snapshot)
            tool["title"] = " ".join(snapshot.title.split())[:MAX_TITLE_CHARS]
            tool["trial"] = None
            if len(tools) == 1:
                tool["trial"] = looked[1] if looked else self._tool_trial(snapshot)
        self.repo.update_video(video.id, tools_json=json.dumps(tools))
        return [
            ToolPage(t["idea_id"], t["name"], t["url"], t["domain"], t["page_text"], _trial_of(t), t.get("title", ""))
            for t in tools
        ]

    def _tool_trial(self, page: PageSnapshot) -> dict[str, Any] | None:
        """A tool to use on camera is a bonus: without one, the homepage is filmed."""
        if self.s.tools is None:
            return None
        self.progress.step(0.3, "Looking for a tool to try")
        try:
            trial = self.s.tools.find(page)
        except Exception as exc:
            log_event("tool_search_failed", logging.WARNING, url=page.url, error=str(exc)[:300])
            return None
        return asdict(trial) if trial else None

    def _help_link(self, page: PageSnapshot) -> dict[str, str] | None:
        """The product's documentation, or else its source code, if the link really opens."""
        for link in find_help_links(page)[:HELP_LINK_TRIES]:
            try:
                target = self.s.pages.load(link.url)
            except Exception as exc:
                log_event("help_link_failed", url=link.url, error=str(exc)[:200])
                continue
            opened = HTTPStatus.OK <= target.status < HTTPStatus.BAD_REQUEST
            if opened and blocked_reason(target) is None:
                return {"label": link.label, "url": link.url}
        return None

    def _write_script(self, video: Video, feedback: str | None) -> Script:
        pages = self._load_pages(video)
        has_aff = self.has_affiliate(video)
        examples = learn.best_examples(self.repo)
        try:
            script = self.writer.write(pages, video.format, examples=examples, feedback=feedback, has_affiliate=has_aff)
            if self.s.safety_checks:
                script = self._fact_check(pages, video, script, examples, has_aff, feedback)
        except ScriptRejected as exc:
            raise Reject(str(exc)) from exc
        page_text = "\n\n".join(p.facts() for p in pages)
        fields: dict[str, Any] = {
            "script_json": script.model_dump_json(),
            "page_text": page_text,
            "feedback": feedback,
        }
        if self.s.safety_checks:
            vector = self.s.llm.embed(self.cfg.gemini.embed_model, script.embedding_text())
            others = [
                unpack(v.embedding)
                for v in self.repo.recent_videos(RECENT_POSTED, [VideoState.POSTED.value])
                if v.embedding
            ]
            if is_duplicate(vector, others, self.cfg.quality.duplicate_threshold):
                raise Reject("script is a near-copy of a recent post (FR-DUP-2)")
            fields["embedding"] = pack(vector)
        self.repo.update_video(video.id, **fields)
        return script

    def _fact_check(
        self,
        pages: list[ToolPage],
        video: Video,
        script: Script,
        examples: list[str],
        has_aff: bool,
        feedback: str | None,
    ) -> Script:
        """FR-FACT-1/2: one rewrite without unsupported sentences, then reject."""
        page_text = "\n\n".join(p.facts() for p in pages)
        script, bad = self._unsupported(script, page_text)
        if not bad:
            return script
        note = "Remove these claims, they are not on the page:\n" + "\n".join(f"- {b.sentence}" for b in bad)
        script = self.writer.write(
            pages,
            video.format,
            examples=examples,
            has_affiliate=has_aff,
            feedback="\n".join(x for x in (feedback, note) if x),
        )
        script, bad = self._unsupported(script, page_text)
        if bad:
            raise Reject("unsupported claim after rewrite: " + bad[0].sentence[:200])
        return script

    def _unsupported(self, script: Script, page_text: str) -> tuple[Script, list[FactResult]]:
        """Claims the page does not back. Unsupported cover words are simply dropped; the hook replaces them."""
        cover = [script.thumbnail_text] if script.thumbnail_text else []
        sentences = split_sentences(" ".join(script.claims())) + cover
        results = check_facts(self.s.llm, self.cfg.gemini.text_model, page_text, sentences)
        if cover and not results[-1].supported:
            script = script.model_copy(update={"thumbnail_text": ""})
        return script, unsupported(results[: len(results) - len(cover)])

    def _script(self, video: Video) -> VideoState:
        self._write_script(video, video.feedback)
        set_mark(self.repo, OWN_SCRIPT_KEY, video.id, False)
        return VideoState.SCRIPTED

    def _record(self, video: Video) -> VideoState:
        script = self.script_of(video)
        tools = self.tools_of(video)
        self.repo.delete_assets(video.id, "recording")
        work = self.work(video)
        for tool_index, tool in enumerate(tools):
            self.progress.step(tool_index / len(tools), f"Recording {tool['domain']}")
            point_ids = [i for i, p in enumerate(script.points) if p.tool_index == tool_index]
            points = [script.points[i] for i in point_ids]
            stops = [
                Stop(
                    p.scroll_target,
                    p.narration,
                    max(narration_seconds(p.narration), MIN_TOOL_S if p.uses_tool else 0.0),
                    _trial_of(tool) if p.uses_tool else None,
                )
                for p in points
            ]
            try:
                intro = narration_seconds(script.hook)
                result = self.s.recorder.record(tool["url"], stops, work / f"rec_{tool_index}", intro)
            except PageBlocked as exc:
                raise Reject(f"{tool['domain']}: {exc}") from exc
            except ToolNotShown as exc:
                return self._without_tool(video, exc)
            timings = [
                asdict(PointTiming(point_ids[t.index], t.start_s, t.end_s, t.found))
                for t in result.points
                if t.index < len(point_ids)
            ]
            self.repo.add_asset(
                video.id,
                "recording",
                result.path,
                result.duration_s,
                {
                    "tool_index": tool_index,
                    "points": timings,
                    "focus": [asdict(f) for f in result.focus],
                    "events": [asdict(e) for e in result.events],
                },
            )
        return VideoState.RECORDED

    def _without_tool(self, video: Video, reason: ToolNotShown) -> VideoState:
        """The script talks about a result viewers would not see: write one without it and film again."""
        log_event("tool_not_shown", logging.WARNING, video_id=video.id, reason=str(reason)[:300])
        tools = [{**t, "trial": None} for t in self.tools_of(video)]
        video = self.repo.update_video(video.id, tools_json=json.dumps(tools))
        if video.id not in marked(self.repo, OWN_SCRIPT_KEY):  # words edited by hand are kept
            self._write_script(video, video.feedback)
        return VideoState.SCRIPTED

    def _voice(self, video: Video) -> VideoState:
        script = self.script_of(video)
        voice = video.voice or pick_voice(self.cfg.voice.voices, self.repo.kv_get("recent_voices", []))
        self.repo.delete_assets(video.id, "voice")
        out_dir = self.work(video) / "voice"
        vo = make_voiceover(self.s.tts, self.s.media, script.segments(), voice, out_dir, self._voice_step)
        self.repo.add_asset(
            video.id,
            "voice",
            vo.path,
            vo.duration_s,
            {"voice": voice, "segments": [asdict(s) for s in vo.segments]},
        )
        if video.voice is None:
            self.repo.kv_push_recent("recent_voices", voice, keep=5)
            self.repo.update_video(video.id, voice=voice)
        return VideoState.VOICED

    def _voice_step(self, index: int, total: int) -> None:
        self.progress.step(index / total, f"Speaking part {index + 1} of {total}")

    def _broll(self, video: Video) -> VideoState:
        script = self.script_of(video)
        self.repo.delete_assets(video.id, "broll")
        used = {
            str(m.get("key") or f"pexels:{m['clip_id']}")
            for m in self.repo.recent_asset_meta("broll", 30)
            if "clip_id" in m
        }
        clips = pick_clips(self.s.stock, script.broll_queries, used, want=2)
        work = self.work(video)
        for i, clip in enumerate(clips):
            self.progress.step(i / len(clips), f"Downloading stock clip {i + 1} of {len(clips)}")
            raw = work / f"broll_raw_{i}.mp4"
            final = work / f"broll_{i}.mp4"
            self.s.stock.download(clip, raw)
            self.s.media.trim(raw, final, BROLL_MAX_S)
            raw.unlink(missing_ok=True)
            self.repo.add_asset(
                video.id,
                "broll",
                final,
                min(clip.duration_s, BROLL_MAX_S),
                {
                    "clip_id": clip.clip_id,
                    "key": clip.key,
                    "source": clip.source,
                    "url": clip.url,
                    "creator": clip.creator,
                },
            )
        if not clips:
            log_event("broll_missing", video_id=video.id)
        return VideoState.BROLL_READY

    def _render(self, video: Video) -> VideoState:
        script = self.script_of(video)
        work = self.work(video)
        voice_asset = self.repo.assets(video.id, "voice")[-1]
        self.progress.step(0.0, "Timing the captions")
        words = self.s.transcriber.transcribe(Path(voice_asset.path))
        captions_path = work / "captions.json"
        captions_path.write_text(json.dumps([asdict(w) for w in words]), encoding="utf-8")
        self.repo.delete_assets(video.id, "captions")
        self.repo.add_asset(video.id, "captions", captions_path, None, {"words": len(words)})
        music_src = self._music(video, work)
        segments = [SegmentTiming(**s) for s in json.loads(voice_asset.meta_json)["segments"]]
        recordings = []
        for asset in self.repo.assets(video.id, "recording"):
            meta = json.loads(asset.meta_json)
            recordings.append(
                RecordingInfo(
                    Path(asset.path).relative_to(work).as_posix(),
                    asset.duration_s or 0.0,
                    [PointTiming(**p) for p in meta["points"]],
                    int(meta["tool_index"]),
                    [Focus(**f) for f in meta.get("focus", [])],
                    [Action(**e) for e in meta["events"]] if "events" in meta else None,
                )
            )
        broll = [Path(a.path).relative_to(work).as_posix() for a in self.repo.assets(video.id, "broll")]
        timeline = build_timeline(
            video.format,
            segments,
            [p.on_screen_text for p in script.points],
            [p.tool_index for p in script.points],
            recordings,
            broll,
            script.hook,
            script.cta,
        )
        tools = [
            {"name": t["name"], "domain": t["domain"], "summary": t.get("summary", "")} for t in self.named_tools(video)
        ]
        voice_src = Path(voice_asset.path).relative_to(work).as_posix()
        captions = build_captions(words, script.segments(), [s.start_s for s in segments])
        headline = script.thumbnail_text or script.hook
        brand = self.cfg.brand.name
        props = build_props(video.format, timeline, captions, voice_src, music_src, tools, brand, headline)
        props_path = work / "props.json"
        write_props(props_path, props)
        self._thumbnail(video, props_path, headline)
        final = work / "final.mp4"
        self.s.renderer.render(composition_for(video.format), props_path, final, self._render_step)
        self.repo.delete_assets(video.id, "render")
        actions = timeline.actions(recordings)
        self.repo.add_asset(
            video.id,
            "render",
            final,
            timeline.duration_s,
            {
                "recording_share": round(timeline.recording_share(), 3),
                "actions": None if actions is None else [asdict(a) for a in actions],
            },
        )
        return VideoState.RENDERED

    def _render_step(self, fraction: float, detail: str) -> None:
        self.progress.step(CAPTIONS_SHARE + (1 - CAPTIONS_SHARE) * fraction, detail)

    def _thumbnail(self, video: Video, props_path: Path, headline: str) -> None:
        """A video without a cover can still be posted, so a drawing problem is only logged."""
        self.repo.delete_assets(video.id, "thumbnail")
        path = props_path.parent / "thumbnail.jpg"
        try:
            self.s.renderer.still(THUMBNAIL, props_path, path)
        except Exception as exc:
            log_event("thumbnail_failed", logging.WARNING, video_id=video.id, error=str(exc)[:500])
            return
        self.repo.add_asset(video.id, "thumbnail", path, None, {"headline": headline})

    def _music(self, video: Video, work: Path) -> str | None:
        levelled = work / "music.wav"
        existing = self.repo.assets(video.id, "music")
        if existing and Path(existing[-1].path).name == levelled.name:
            return levelled.name
        track = (
            Path(existing[-1].path)  # chosen by an older version, which did not level it
            if existing
            else pick_music(self.paths.music, self.repo.kv_get("recent_music", []))
        )
        if track is None:
            log_event("music_missing", video_id=video.id)
            return None
        self.s.media.loudnorm(track, levelled, MUSIC_LUFS)
        self.repo.delete_assets(video.id, "music")
        self.repo.add_asset(video.id, "music", levelled, None, {"track": track.name})
        self.repo.kv_push_recent("recent_music", track.name, keep=5)
        return levelled.name

    def _check(self, video: Video) -> VideoState:
        script = self.script_of(video)
        render = self.repo.assets(video.id, "render")[-1]
        final = Path(render.path)
        voice = Path(self.repo.assets(video.id, "voice")[-1].path)
        q = self.cfg.quality
        problems = checks.probe_problems(self.s.media.probe(final), q)
        problems += checks.silence_problems(self.s.media.silences(voice, checks.MAX_SILENCE_S, -40.0))
        problems += checks.silence_problems(self.s.media.silences(final, checks.MAX_SILENCE_S, -50.0))
        captions = json.loads(Path(self.repo.assets(video.id, "captions")[-1].path).read_text(encoding="utf-8"))
        transcript = " ".join(Word(**w).text for w in captions)
        problems += checks.transcript_problems(transcript, script.narration_text())
        caption = self.caption_for(video)
        share = float(json.loads(render.meta_json).get("recording_share", 0))
        scan = " ".join([script.title, caption, script.narration_text()])
        problems += checks.content_problems(
            caption, self.has_affiliate(video), scan, q.banned_words, share, q.min_recording_share
        )
        if problems:
            raise Reject("QA: " + "; ".join(problems))
        if self.s.safety_checks:
            log = json.loads(render.meta_json).get("actions")
            actions = None if log is None else [Action(**a) for a in log]
            return self._gate(video, script, caption, final, actions)
        return VideoState.CHECKED

    def _gate(
        self, video: Video, script: Script, caption: str, final: Path, actions: list[Action] | None
    ) -> VideoState:
        """FR-GATE-1..4."""
        q = self.cfg.quality
        self.progress.step(0.5, "Reviewing the finished video")
        frames = self.s.media.sample_frames(final, FRAME_COUNT)
        result = judge(
            self.s.llm,
            self.cfg.gemini.judge_model,
            script,
            caption,
            frames,
            q.gate_min_avg,
            q.gate_min_single,
            self.s.media.duration(final),
            actions,
        )
        attempt = video.gate_attempts + 1
        self.repo.add_gate_score(
            video_id=video.id,
            attempt=attempt,
            passed=result.passed,
            reasons_json=json.dumps(result.reasons),
            **result.scores,
        )
        self.repo.update_video(video.id, gate_attempts=attempt)
        if result.passed:
            return VideoState.CHECKED
        own_script = video.id in marked(self.repo, OWN_SCRIPT_KEY)
        # A new script films the same page again, which has never rescued weak footage: go on to a better idea.
        weak_footage = result.scores["visual"] < q.gate_min_single
        if own_script or weak_footage or attempt >= MAX_GATE_ATTEMPTS:
            worst = min(result.scores, key=lambda c: result.scores[c])
            why = "with your script" if own_script else "twice" if attempt >= MAX_GATE_ATTEMPTS else "on its footage"
            raise Reject(
                f"score gate failed {why} (avg {result.average:.1f}); "
                f"weakest: {worst} {result.scores[worst]:.0f}/10 - {result.reasons.get(worst, '')}"
            )
        log_event("gate_retry", video_id=video.id, scores=result.scores)
        self._write_script(self.repo.get_video(video.id), result.feedback())
        return VideoState.SCRIPTED

    def _queue(self, video: Video) -> VideoState:
        taken = {v.slot_at for v in self.repo.videos_in([VideoState.QUEUED]) if v.slot_at}
        slot = next_free_slot(self.s.now(), taken, self.cfg.slots, self.cfg.audience_timezone, self.posts_per_day)
        self.repo.update_video(video.id, slot_at=slot)
        return VideoState.QUEUED
