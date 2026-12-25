"""Production stages: idea -> script -> recording -> voice -> b-roll -> render -> checks -> queue (section 3.2)."""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from reels_bot.broll.pexels import pick_clips
from reels_bot.db.models import PIPELINE_ORDER, Video, VideoState
from reels_bot.formats import FORMATS, choose_format
from reels_bot.gemini import QuotaExhausted
from reels_bot.ideas.score import IdeaService, affiliate_for
from reels_bot.interfaces import PageBlocked, PointTiming, Word
from reels_bot.ops.killswitch import KillSwitch
from reels_bot.ops.log import log_event
from reels_bot.ops.scheduler import next_free_slot
from reels_bot.publish.common import brand_name, build_caption, final_hashtags, with_utm
from reels_bot.qa import checks
from reels_bot.qa.duplicates import RECENT_POSTED, is_duplicate, pack, unpack
from reels_bot.qa.factcheck import check_facts, split_sentences, unsupported
from reels_bot.qa.gate import FRAME_COUNT, judge
from reels_bot.record.detect import blocked_reason
from reels_bot.render.remotion import build_props, composition_for, pick_music, write_props
from reels_bot.render.timeline import RecordingInfo, build_timeline
from reels_bot.script.writer import Script, ScriptRejected, ScriptWriter, ToolPage
from reels_bot.services import Services
from reels_bot.stats import learn
from reels_bot.voice.tts import SegmentTiming, make_voiceover, pick_voice

MAX_ATTEMPTS = 3  # NFR-3
MAX_GATE_ATTEMPTS = 2  # FR-GATE-3
BROLL_MAX_S = 6.0


class QuotaStop(Exception):
    """Raised by advance() when Gemini's daily quota runs out; carries the parked video."""

    def __init__(self, video: Video) -> None:
        super().__init__(f"video {video.id} parked: Gemini daily quota used up")
        self.video = video


IDEAS_PER_SLOT = 4  # ideas tried per needed video before giving up for the day


class Reject(Exception):
    """The video must never be posted."""


class Producer:
    def __init__(self, services: Services, killswitch: KillSwitch, posts_per_day: int = 1) -> None:
        self.s = services
        self.cfg = services.settings.config
        self.paths = services.settings.paths
        self.repo = services.repo
        self.killswitch = killswitch
        self.posts_per_day = posts_per_day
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
        while video.state in self.stages:
            stage = self.stages[video.state]
            try:
                next_state = stage(video)
            except QuotaExhausted as exc:
                # Not the video's fault: park it at its last good state without spending an attempt,
                # and stop the run (produce catches this), since every later Gemini call would fail too.
                log_event("gemini_quota_exhausted", logging.WARNING, video_id=video.id, state=video.state)
                parked = self.repo.transition(video.id, VideoState.FAILED, str(exc)[:500], last_error=str(exc)[:1000])
                raise QuotaStop(parked) from exc
            except Reject as exc:
                log_event("video_rejected", video_id=video.id, state=video.state, reason=str(exc))
                return self.repo.transition(
                    video.id, VideoState.REJECTED, str(exc)[:500], reject_reason=str(exc)[:1000]
                )
            except Exception as exc:
                return self._fail(video, exc)
            video = self.repo.transition(video.id, next_state)
            log_event("video_state", video_id=video.id, state=next_state.value)
        return video

    def _fail(self, video: Video, exc: Exception) -> Video:
        attempts = video.attempts + 1
        error = f"{type(exc).__name__}: {exc}"[:1000]
        log_event("video_failed", video_id=video.id, state=video.state, attempts=attempts, error=error)
        if attempts >= MAX_ATTEMPTS:
            return self.repo.transition(
                video.id,
                VideoState.REJECTED,
                "failed 3 times",
                attempts=attempts,
                last_error=error,
                reject_reason=f"failed {attempts} times; last error: {error}",
            )
        return self.repo.transition(video.id, VideoState.FAILED, error[:500], attempts=attempts, last_error=error)

    def resume_unfinished(self, out: list[Video]) -> None:
        """Retry failed videos from their last finished state and continue interrupted ones (appends to out)."""
        for video in self.repo.videos_in([VideoState.FAILED]):
            self.repo.transition(video.id, VideoState(video.last_good_state), "retry")
            out.append(self.advance(video.id))
        in_progress = [s for s in PIPELINE_ORDER if s not in (VideoState.QUEUED, VideoState.POSTED)]
        for video in self.repo.videos_in(in_progress):
            out.append(self.advance(video.id))

    def queued_count(self) -> int:
        return len(self.repo.videos_in([VideoState.QUEUED]))

    def target_new(self, requested: int | None = None) -> int:
        """FR-SCH-1: enough for the next day's slots plus one spare; FR-KILL-2: at most 5 queued while paused."""
        queued = self.queued_count()
        need = requested if requested is not None else max(0, self.posts_per_day + 1 - queued)
        if self.killswitch.is_paused():
            need = min(need, max(0, 5 - queued))
        return need

    def produce(self, count: int | None = None) -> list[Video]:
        results: list[Video] = []
        try:
            self._produce(count, results)
        except QuotaStop as stop:
            # The parked video resumes on the next run, once the daily quota has reset.
            results.append(stop.video)
            log_event("produce_stopped", logging.WARNING, reason="gemini daily quota used up")
        return results

    def _produce(self, count: int | None, results: list[Video]) -> None:
        self.resume_unfinished(results)
        need = self.target_new(count)
        if need <= 0:
            return
        ideas = IdeaService(self.repo, self.cfg, self.s.llm, self.s.pages, learn.category_bonus(self.repo))
        fresh = self.repo.ideas_with_status("new")
        if not fresh:
            ideas.store(ideas.collect(self.s.sources))
            fresh = self.repo.ideas_with_status("new")
        ranked = [r.idea_id for r in ideas.rank(fresh)]
        made = 0
        tries = 0
        while made < need and ranked and tries < need * IDEAS_PER_SLOT:
            tries += 1
            video = self._create_video(ranked)
            video = self.advance(video.id)
            results.append(video)
            if video.state == VideoState.QUEUED.value:
                made += 1
        log_event("produce_done", made=made, needed=need, tried=tries)

    def _recent_formats(self) -> list[str]:
        """Formats of recent non-rejected videos, oldest first."""
        videos = [v for v in self.repo.recent_videos(20) if v.state != VideoState.REJECTED.value]
        return [v.format for v in reversed(videos)]

    def _create_video(self, ranked: list[int]) -> Video:
        """Take the best idea (and extra ideas for multi-tool formats); never repeat the last format."""
        lead = self.repo.get_idea(ranked[0])
        recent = self._recent_formats()
        fmt = choose_format(
            lead.suggested_format, recent[-1] if recent else None, list(self.cfg.formats), len(ranked), recent
        )
        chosen = ranked[: FORMATS[fmt].tools]
        del ranked[: len(chosen)]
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
        video = self.repo.create_video(lead.id, fmt)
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

    def links_for(self, video: Video) -> list[str]:
        links = []
        for tool in self.tools_of(video):
            url = affiliate_for(tool["domain"], self.cfg.affiliates) or tool["url"]
            links.append(with_utm(url, video.id))
        if self.cfg.link_in_bio_url:
            links.append(with_utm(self.cfg.link_in_bio_url, video.id))
        return links

    def brands_of(self, video: Video) -> list[str]:
        return [brand_name(str(t["name"]), str(t.get("domain", ""))) for t in self.tools_of(video)]

    def hashtags_for(self, video: Video) -> list[str]:
        return final_hashtags(self.script_of(video).hashtags, self.brands_of(video), self.cfg.channel_hashtags)

    def caption_for(self, video: Video) -> str:
        script = self.script_of(video)
        metas = [json.loads(a.meta_json) for a in self.repo.assets(video.id, "broll")]
        credits = [(str(m.get("creator", "")), str(m.get("source", "pexels"))) for m in metas]
        return build_caption(
            script.caption,
            self.hashtags_for(video),
            self.links_for(video),
            self.has_affiliate(video),
            [c for c in credits if c[0]],
        )

    # ------------------------------------------------------------------ stages
    def _load_pages(self, video: Video) -> list[ToolPage]:
        tools = self.tools_of(video)
        for tool in tools:
            if tool.get("page_text"):
                continue
            snapshot = self.s.pages.load(tool["url"])
            reason = blocked_reason(snapshot)
            if reason:
                raise Reject(f"{tool['domain']}: {reason}")
            tool["page_text"] = snapshot.text
        self.repo.update_video(video.id, tools_json=json.dumps(tools))
        return [ToolPage(t["idea_id"], t["name"], t["url"], t["domain"], t["page_text"]) for t in tools]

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
        page_text = "\n\n".join(p.page_text for p in pages)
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
        page_text = "\n\n".join(p.page_text for p in pages)
        model = self.cfg.gemini.text_model
        bad = unsupported(check_facts(self.s.llm, model, page_text, split_sentences(" ".join(script.segments()[:-1]))))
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
        bad = unsupported(check_facts(self.s.llm, model, page_text, split_sentences(" ".join(script.segments()[:-1]))))
        if bad:
            raise Reject("unsupported claim after rewrite: " + bad[0].sentence[:200])
        return script

    def _script(self, video: Video) -> VideoState:
        self._write_script(video, video.feedback)
        return VideoState.SCRIPTED

    def _record(self, video: Video) -> VideoState:
        script = self.script_of(video)
        tools = self.tools_of(video)
        self.repo.delete_assets(video.id, "recording")
        work = self.work(video)
        for tool_index, tool in enumerate(tools):
            point_ids = [i for i, p in enumerate(script.points) if p.tool_index == tool_index]
            targets = [script.points[i].scroll_target for i in point_ids]
            try:
                result = self.s.recorder.record(tool["url"], targets, work / f"rec_{tool_index}")
            except PageBlocked as exc:
                raise Reject(f"{tool['domain']}: {exc}") from exc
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
                {"tool_index": tool_index, "points": timings},
            )
        return VideoState.RECORDED

    def _voice(self, video: Video) -> VideoState:
        script = self.script_of(video)
        voice = video.voice or pick_voice(self.cfg.voice.voices, self.repo.kv_get("recent_voices", []))
        self.repo.delete_assets(video.id, "voice")
        vo = make_voiceover(self.s.tts, self.s.media, script.segments(), voice, self.work(video) / "voice")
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

    def _broll(self, video: Video) -> VideoState:
        script = self.script_of(video)
        self.repo.delete_assets(video.id, "broll")
        used = {
            str(m.get("key") or f"pexels:{m['clip_id']}")
            for m in self.repo.recent_asset_meta("broll", 30)
            if "clip_id" in m
        }
        # One clip, for the CTA: the hook plays over the recording, and the caption credits only what is shown.
        clips = pick_clips(self.s.stock, script.broll_queries, used, want=1)
        work = self.work(video)
        for i, clip in enumerate(clips):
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
        tools = [{"name": t["name"], "domain": t["domain"]} for t in self.tools_of(video)]
        voice_src = Path(voice_asset.path).relative_to(work).as_posix()
        props = build_props(video.format, timeline, words, voice_src, music_src, tools)
        props_path = work / "props.json"
        write_props(props_path, props)
        final = work / "final.mp4"
        self.s.renderer.render(composition_for(video.format), props_path, final)
        self.repo.delete_assets(video.id, "render")
        self.repo.add_asset(
            video.id,
            "render",
            final,
            timeline.duration_s,
            {"recording_share": round(timeline.recording_share(), 3)},
        )
        return VideoState.RENDERED

    def _music(self, video: Video, work: Path) -> str | None:
        existing = self.repo.assets(video.id, "music")
        if existing:
            return Path(existing[-1].path).relative_to(work).as_posix()
        track = pick_music(self.paths.music, self.repo.kv_get("recent_music", []))
        if track is None:
            log_event("music_missing", video_id=video.id)
            return None
        dst = work / f"music{track.suffix.lower()}"
        shutil.copyfile(track, dst)
        self.repo.add_asset(video.id, "music", dst, None, {"track": track.name})
        self.repo.kv_push_recent("recent_music", track.name, keep=5)
        return dst.name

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
            return self._gate(video, script, caption, final)
        return VideoState.CHECKED

    def _gate(self, video: Video, script: Script, caption: str, final: Path) -> VideoState:
        """FR-GATE-1..4."""
        q = self.cfg.quality
        frames = self.s.media.sample_frames(final, FRAME_COUNT)
        result = judge(
            self.s.llm,
            self.cfg.gemini.judge_model,
            script,
            caption,
            frames,
            q.gate_min_avg,
            q.gate_min_single,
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
        if attempt >= MAX_GATE_ATTEMPTS:
            raise Reject(f"score gate failed twice (avg {result.average:.1f})")
        log_event("gate_retry", video_id=video.id, scores=result.scores)
        self._write_script(self.repo.get_video(video.id), result.feedback())
        return VideoState.SCRIPTED

    def _queue(self, video: Video) -> VideoState:
        taken = {v.slot_at for v in self.repo.videos_in([VideoState.QUEUED]) if v.slot_at}
        slot = next_free_slot(self.s.now(), taken, self.cfg.slots, self.cfg.audience_timezone, self.posts_per_day)
        self.repo.update_video(video.id, slot_at=slot)
        return VideoState.QUEUED
