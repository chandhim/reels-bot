"""What went wrong with a video, what to do about it, and where a retry must restart."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from reels_bot.db.models import PIPELINE_ORDER, GateScore, Video, VideoState
from reels_bot.db.repo import Repo

MAX_ATTEMPTS = 3  # NFR-3
CRITERIA = ("hook", "clarity", "usefulness", "visual")
FAILED_3_TIMES = "failed 3 times"
DISCARDED = "removed by you"

# Files a video needs on disk before the stage that starts from each state can run.
_NEEDS: dict[str, tuple[str, ...]] = {
    VideoState.RECORDED.value: ("recording",),
    VideoState.VOICED.value: ("recording", "voice"),
    VideoState.BROLL_READY.value: ("recording", "voice"),
    VideoState.RENDERED.value: ("recording", "voice", "captions", "render"),
    VideoState.CHECKED.value: ("render",),
}


class NotRetryable(ValueError):
    pass


@dataclass(frozen=True)
class Diagnosis:
    title: str
    reason: str
    next_step: str
    action: str  # retry | doctor | wait | skip | review
    action_label: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- restart point


def files_ready(repo: Repo, video: Video, state: str) -> bool:
    for kind in _NEEDS.get(state, ()):
        assets = repo.assets(video.id, kind)
        if not assets or not all(Path(a.path).is_file() for a in assets):
            return False
    # B-roll is optional, but a clip that was recorded in the database must still exist.
    if state == VideoState.BROLL_READY.value:
        return all(Path(a.path).is_file() for a in repo.assets(video.id, "broll"))
    return True


def resume_state(repo: Repo, video: Video) -> VideoState:
    """The last finished state, or an earlier one when its files were cleaned up."""
    try:
        state = VideoState(video.last_good_state)
    except ValueError:
        return VideoState.IDEA_SELECTED
    if state not in PIPELINE_ORDER or state in (VideoState.QUEUED, VideoState.POSTED) or not video.script_json:
        return VideoState.IDEA_SELECTED
    return state if files_ready(repo, video, state.value) else VideoState.SCRIPTED


def _was_judged(video: Video) -> bool:
    """Rejected because of its content, rather than because a step kept crashing."""
    return video.state == VideoState.REJECTED.value and FAILED_3_TIMES not in (video.reject_reason or "")


def gate_feedback(gates: list[GateScore]) -> str | None:
    if not gates or gates[-1].passed:
        return None
    last = gates[-1]
    reasons = json.loads(last.reasons_json or "{}")
    return "\n".join(f"- {c} scored {getattr(last, c):.0f}/10: {reasons.get(c, '')}" for c in CRITERIA)


def check_retryable(video: Video) -> None:
    if video.state in (VideoState.QUEUED.value, VideoState.POSTED.value):
        raise NotRetryable(f"Video #{video.id} is already {video.state}; there is nothing to retry.")


def reset_for_retry(repo: Repo, video_id: int) -> Video:
    """Put a failed, rejected or interrupted video back into the pipeline with a clean slate.

    A video rejected for its content starts again from the script: checking the same file twice
    gives the same answer. A crashed one continues from its last finished step.
    """
    video = repo.get_video(video_id)
    check_retryable(video)
    judged = _was_judged(video)
    target = VideoState.IDEA_SELECTED if judged else resume_state(repo, video)
    fields: dict[str, Any] = {"attempts": 0, "gate_attempts": 0, "last_error": None, "reject_reason": None}
    if judged:
        fields["feedback"] = gate_feedback(repo.gate_scores(video_id))
        # The site may have changed since; the new script must be written from the page as it is now.
        tools = [{**tool, "page_text": ""} for tool in json.loads(video.tools_json or "[]")]
        fields["tools_json"] = json.dumps(tools)
    return repo.transition(video_id, target, "retry requested", cleaned=False, slot_at=None, **fields)


# ------------------------------------------------------------------- diagnosis

_SETUP = re.compile(r"is not set|not on PATH|not installed|No module named|Executable doesn't exist|API key", re.I)
_QUOTA = re.compile(r"daily limit of|\b429\b|RESOURCE_EXHAUSTED|quota", re.I)
_NETWORK = re.compile(
    r"disconnected|timed? ?out|Timeout|ConnectError|ReadError|RemoteProtocolError|net::ERR_|\b50[0234]\b|getaddrinfo",
    re.I,
)
_BLOCKED = re.compile(r"captcha or bot check|login required|page is mostly blank|homepage returned HTTP", re.I)

_RETRY = ("retry", "Retry video")


def _gate_reason(gates: list[GateScore]) -> str:
    last = gates[-1]
    reasons = json.loads(last.reasons_json or "{}")
    average = sum(getattr(last, c) for c in CRITERIA) / len(CRITERIA)
    worst = min(CRITERIA, key=lambda c: getattr(last, c))
    shown = int(average * 10 + 0.5) / 10  # round half up, as the score chips in Studio do
    text = f"Average {shown}/10. Weakest: {worst} at {getattr(last, worst):.0f}/10."
    return f"{text} {reasons[worst]}" if reasons.get(worst) else text


def _diagnose_rejection(reason: str, gates: list[GateScore]) -> Diagnosis | None:
    if "score gate" in reason and gates:
        return Diagnosis(
            "Quality review score too low",
            _gate_reason(gates),
            "Retry writes a new script from this feedback, records the site again and re-renders.",
            *_RETRY,
        )
    if reason.startswith("QA:"):
        return Diagnosis(
            "Failed the technical checks",
            reason.removeprefix("QA:").strip(),
            "Retry rebuilds the video from a new script.",
            *_RETRY,
        )
    if "unsupported claim" in reason:
        return Diagnosis(
            "Script said something the tool's page does not",
            reason.split(":", 1)[-1].strip(),
            "Retry writes a new script and checks it again.",
            *_RETRY,
        )
    if "script failed validation" in reason:
        return Diagnosis(
            "Script did not follow the format rules",
            reason.split(":", 1)[-1].strip(),
            "This is usually a one-off. Retry asks for a new script.",
            *_RETRY,
        )
    if "near-copy" in reason:
        return Diagnosis(
            "Too similar to a recent post",
            "The script nearly repeats a video you already posted.",
            "Produce a new video instead; it will use a different idea.",
            "skip",
            "Retry anyway",
        )
    if _BLOCKED.search(reason):
        return Diagnosis(
            "The tool's website cannot be recorded",
            reason,
            "Produce a new video instead; retrying rarely helps because the site itself blocks recording.",
            "skip",
            "Retry anyway",
        )
    return None


def _diagnose_error(error: str) -> Diagnosis:
    if _SETUP.search(error):
        return Diagnosis(
            "Something is missing on this computer",
            error,
            "Run Doctor to see what to install or configure, then retry.",
            "doctor",
            "Retry video",
        )
    if _QUOTA.search(error):
        return Diagnosis(
            "Daily free limit reached",
            error,
            "The next run after the limit resets carries on with this video. Google resets its limits at midnight "
            "Pacific time; the bot's own limit resets at 00:00 UTC.",
            "wait",
            "Retry video",
        )
    if _NETWORK.search(error):
        return Diagnosis(
            "A connection problem interrupted the run",
            error,
            "Check your internet connection, then retry. Finished steps are kept.",
            *_RETRY,
        )
    return Diagnosis("A production step crashed", error, "Retry continues from the last finished step.", *_RETRY)


def diagnose(video: Video, gates: list[GateScore], *, running: bool = False, held: bool = False) -> Diagnosis | None:
    """Plain-language explanation for a video that needs attention; None when it is fine."""
    if running or video.state in (VideoState.QUEUED.value, VideoState.POSTED.value):
        return None
    if (video.reject_reason or "").startswith(DISCARDED):
        return None
    if held:
        return Diagnosis(
            "Script is waiting for your OK",
            "Filming starts after you approve the script.",
            "Open the video, read or edit the script, then approve it.",
            "review",
            "Approve and film",
        )
    if video.state == VideoState.REJECTED.value:
        reason = video.reject_reason or "No reason was recorded."
        return _diagnose_rejection(reason, gates) or _diagnose_error(video.last_error or reason)
    if video.state == VideoState.FAILED.value:
        return _diagnose_error(video.last_error or "No error was recorded.")
    return Diagnosis(
        "Stopped part-way",
        "This video still has steps to run, and nothing is working on it now.",
        "Continue picks up from the last finished step.",
        "retry",
        "Continue video",
    )
