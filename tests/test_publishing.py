"""Uploads that go wrong: never post twice, never block the queue, never mistake one video for another."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from reels_bot.app import App
from reels_bot.db.models import Video, VideoState
from reels_bot.interfaces import PublishError, PublishRequest, PublishResult
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.common import mentions_video
from reels_bot.publish.youtube import YouTubeClient
from tests.conftest import Env
from tests.fakes import FakePublisher


def _bot(env: Env) -> App:
    bot = env.app()
    bot.publisher.sleep = lambda _seconds: None
    return bot


def _queued(env: Env, bot: App) -> Video:
    return next(v for v in bot.produce(count=1) if v.state == VideoState.QUEUED.value)


def _arrives_but_reports(error: Exception, times: int, publisher: FakePublisher) -> Callable[..., PublishResult]:
    """The platform receives the video, yet the bot only sees an error."""
    real = publisher.publish
    left = [error] * times

    def publish(request: PublishRequest) -> PublishResult:
        result = real(request)
        if left:
            raise left.pop()
        return result

    return publish


@pytest.mark.parametrize("error", [PublishError("HTTP 503", kind="temporary"), TimeoutError("timed out")])
def test_an_upload_that_arrived_despite_an_error_is_not_repeated(
    env: Env, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    bot, youtube = _bot(env), env.publishers["youtube"]
    video = _queued(env, bot)
    monkeypatch.setattr(youtube, "publish", _arrives_but_reports(error, 1, youtube))
    assert bot.publisher.publish_now(video) == {"youtube": "posted"}
    assert len(youtube.uploads) == 1
    post = env.repo.get_post(video.id, "youtube")
    assert post is not None and post.remote_id == "youtube-1"


def test_a_new_upload_gets_time_to_be_listed_before_the_next_try(env: Env) -> None:
    bot, waits = _bot(env), list[float]()
    bot.publisher.sleep = waits.append
    env.publishers["youtube"].errors = [PublishError("HTTP 503", kind="temporary")]
    bot.publisher.publish_now(_queued(env, bot))
    assert sum(waits) >= 15


def _listed_after(looks: int, publisher: FakePublisher) -> Callable[[PublishRequest], PublishResult | None]:
    """The platform takes a while to list a new upload."""
    real, seen = publisher.find_existing, []

    def find(request: PublishRequest) -> PublishResult | None:
        seen.append(request)
        return real(request) if len(seen) > looks else None

    return find


def test_a_failed_post_is_looked_for_before_the_next_try(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, youtube = _bot(env), env.publishers["youtube"]
    video = _queued(env, bot)
    monkeypatch.setattr(youtube, "publish", _arrives_but_reports(PublishError("odd", kind="permanent"), 1, youtube))
    monkeypatch.setattr(youtube, "find_existing", _listed_after(1, youtube))
    assert bot.publisher.publish_now(video) == {"youtube": "failed"}
    waits: list[float] = []
    bot.publisher.sleep = waits.append
    assert bot.publisher.publish_now(env.repo.get_video(video.id)) == {"youtube": "posted"}
    assert len(youtube.uploads) == 1
    assert waits[0] >= 15, "posting again right away must not look too early"


def test_a_last_look_finds_a_video_that_arrived_despite_the_final_error(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, youtube = _bot(env), env.publishers["youtube"]
    video = _queued(env, bot)
    monkeypatch.setattr(youtube, "publish", _arrives_but_reports(PublishError("odd", kind="permanent"), 1, youtube))
    assert bot.publisher.publish_now(video) == {"youtube": "posted"}


def test_a_post_skipped_at_a_limit_is_looked_for_too(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, youtube = _bot(env), env.publishers["youtube"]
    video = _queued(env, bot)
    errors = [PublishError("HTTP 503", kind="temporary"), PublishError("daily limit", kind="limit")]
    real = youtube.publish

    def publish(request: PublishRequest) -> PublishResult:
        if len(errors) != 1:
            real(request)
        raise errors.pop(0)

    monkeypatch.setattr(youtube, "publish", publish)
    monkeypatch.setattr(youtube, "find_existing", _listed_after(1, youtube))
    assert bot.publisher.publish_now(video) == {"youtube": "skipped"}
    assert bot.publisher.publish_now(env.repo.get_video(video.id)) == {"youtube": "posted"}
    assert len(youtube.uploads) == 1


def test_a_video_whose_files_are_gone_cannot_block_the_queue(env: Env) -> None:
    bot = _bot(env)
    video = _queued(env, bot)
    env.repo.delete_assets(video.id, "render")
    for _ in range(3):
        assert bot.publisher.publish_now(env.repo.get_video(video.id)) == {"youtube": "failed"}
    assert env.repo.get_video(video.id).state == VideoState.REJECTED.value


def test_nothing_is_uploaded_while_it_is_unknown_whether_it_arrived(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, youtube = _bot(env), env.publishers["youtube"]
    video = _queued(env, bot)
    monkeypatch.setattr(youtube, "publish", _arrives_but_reports(TimeoutError(), 1, youtube))

    def offline(_request: PublishRequest) -> PublishResult | None:
        raise TimeoutError

    monkeypatch.setattr(youtube, "find_existing", offline)
    assert bot.publisher.publish_now(video) == {"youtube": "failed"}
    assert len(youtube.uploads) == 1


def test_a_dropped_connection_is_counted_and_cannot_block_the_queue(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bot = _bot(env)
    video = _queued(env, bot)

    def dropped(_request: PublishRequest) -> PublishResult:
        raise ConnectionResetError("gone")

    monkeypatch.setattr(env.publishers["youtube"], "publish", dropped)
    for _ in range(3):
        slot = env.repo.get_video(video.id).slot_at
        assert slot is not None
        env.clock.now = slot
        bot.publish_due()
    after = env.repo.get_video(video.id)
    assert after.state == VideoState.REJECTED.value
    post = env.repo.get_post(video.id, "youtube")
    assert post is not None and "ConnectionResetError" in (post.error or "")


def test_a_video_of_another_post_is_not_taken_for_this_one(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Posts copied from another copy of the bot can carry the same video number."""
    bot, youtube = _bot(env), env.publishers["youtube"]
    old, new = _queued(env, bot), _queued(env, bot)
    bot.publisher.publish_now(old)
    taken = env.repo.get_post(old.id, "youtube")
    assert taken is not None and taken.remote_id
    monkeypatch.setattr(youtube, "find_existing", lambda _r: PublishResult(str(taken.remote_id), "u"))
    youtube.errors = [PublishError("HTTP 503", kind="temporary")]
    assert bot.publisher.publish_now(new) == {"youtube": "posted"}
    post = env.repo.get_post(new.id, "youtube")
    assert post is not None and post.remote_id == "youtube-2"


def test_a_video_number_is_matched_whole() -> None:
    assert mentions_video("🔗 https://x.example/?utm_content=16\n\nStock", 16)
    assert mentions_video("https://x.example/?utm_content=16&ref=1", 16)
    assert not mentions_video("https://x.example/?utm_content=160", 16)
    assert not mentions_video(None, 16)


class _Uploads:
    """Stands in for the YouTube service: one recent upload with the given description."""

    def __init__(self, description: str) -> None:
        self.description = description

    def channels(self) -> Any:
        found = {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "U"}}}]}
        return SimpleNamespace(list=lambda **_: SimpleNamespace(execute=lambda: found))

    def playlistItems(self) -> Any:
        found = {"items": [{"snippet": {"description": self.description, "resourceId": {"videoId": "abc"}}}]}
        return SimpleNamespace(list=lambda **_: SimpleNamespace(execute=lambda: found))


def test_youtube_does_not_mistake_video_160_for_video_16(tmp_path: Path) -> None:
    client = YouTubeClient(TokenStore(tmp_path), None)
    request = PublishRequest(16, tmp_path / "v.mp4", "T", "d", [], True, "")
    client._service = _Uploads("https://x.example/?utm_content=160")
    assert client.find_existing(request) is None
    client._service = _Uploads("https://x.example/?utm_content=16")
    found = client.find_existing(request)
    assert found is not None and found.remote_id == "abc"


@pytest.mark.parametrize(("problem", "kind"), [("TransportError", "temporary"), ("RefreshError", "account")])
def test_being_offline_is_not_an_account_problem(tmp_path: Path, problem: str, kind: str) -> None:
    exceptions = pytest.importorskip("google.auth.exceptions")

    def refresh(_request: object) -> None:
        raise getattr(exceptions, problem)("no")

    client = YouTubeClient(TokenStore(tmp_path), None)
    client._creds = SimpleNamespace(valid=False, refresh=refresh)
    with pytest.raises(PublishError) as caught:
        client._credentials()
    assert caught.value.kind == kind
