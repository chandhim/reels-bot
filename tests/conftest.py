from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from reels_bot.app import App
from reels_bot.config import AppConfig, Paths, Secrets, Settings, load_app_config
from reels_bot.db.repo import Repo
from reels_bot.ops.log import setup_logging
from reels_bot.services import Services
from tests.fakes import (
    FakeAlerter,
    FakeLLM,
    FakeMedia,
    FakePages,
    FakePublisher,
    FakeRecorder,
    FakeRenderer,
    FakeSource,
    FakeStock,
    FakeTranscriber,
    FakeTTS,
    candidates,
)

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Env:
    tmp: Path
    config: AppConfig
    repo: Repo
    llm: FakeLLM
    pages: FakePages
    recorder: FakeRecorder
    tts: FakeTTS
    media: FakeMedia
    stock: FakeStock
    renderer: FakeRenderer
    alerter: FakeAlerter
    clock: Clock
    publishers: dict[str, FakePublisher]
    sources: list[Any] = field(default_factory=list)

    def services(self, **overrides: Any) -> Services:
        paths = Paths(self.tmp)
        paths.ensure()
        settings = Settings(self.config, Secrets(), paths)
        base = dict(
            settings=settings,
            repo=self.repo,
            llm=self.llm,
            pages=self.pages,
            recorder=self.recorder,
            tts=self.tts,
            media=self.media,
            stock=self.stock,
            transcriber=FakeTranscriber(self.tts),
            renderer=self.renderer,
            sources=self.sources,
            alerter=self.alerter,
            publishers=dict(self.publishers),
            stats_sources=dict(self.publishers),
            now=self.clock,
        )
        base.update(overrides)
        return Services(**base)

    def app(self, **overrides: Any) -> App:
        return App(self.services(**overrides))


def base_config(**updates: Any) -> AppConfig:
    config = load_app_config(ROOT / "config.yaml")
    data = config.model_dump()
    data.update(
        {
            "dry_run": False,
            "review_scripts": False,
            "require_approval": False,
            "formats": ["tool_spotlight"],
            "posts_per_day": 1,
        }
    )
    data["gemini"] = {
        "text_model": "fake-text",
        "judge_model": "fake-judge",
        "embed_model": "fake-embed",
        "max_calls_per_day": 200,
    }
    data.update(updates)
    return AppConfig.model_validate(data)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    setup_logging(tmp_path / "logs", console=False)
    repo = Repo.open(tmp_path / "data" / "reels.db")
    music = tmp_path / "assets" / "music"
    music.mkdir(parents=True)
    for i in range(6):
        (music / f"track{i}.mp3").write_bytes(b"mp3")
    tts = FakeTTS()
    return Env(
        tmp=tmp_path,
        config=base_config(),
        repo=repo,
        llm=FakeLLM(),
        pages=FakePages({"captcha": "captcha_page.html", "login": "login_page.html"}),
        recorder=FakeRecorder(),
        tts=tts,
        media=FakeMedia(),
        stock=FakeStock(),
        renderer=FakeRenderer(),
        alerter=FakeAlerter(),
        clock=Clock(datetime(2026, 12, 14, 6, 0)),  # 01:00 New York
        publishers={"youtube": FakePublisher("youtube")},
        sources=[FakeSource("hackernews", candidates(12))],
    )
