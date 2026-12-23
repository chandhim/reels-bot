"""Dashboard admin: keys, settings, sign-in, jobs and schedule, without touching the real PC."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("ruamel.yaml")

from dotenv import dotenv_values
from fastapi.testclient import TestClient

from reels_bot.dashboard import schedule, setup_io
from reels_bot.dashboard.admin import Admin
from reels_bot.dashboard.jobs import JobError, JobRunner
from reels_bot.dashboard.server import TOKEN_HEADER, create_app
from reels_bot.dashboard.signin import SignIn, SignInError
from tests.conftest import Env

TOKEN = "test-token"
REPO = Path(__file__).resolve().parents[1]
FAKE_CLI = [sys.executable, "-c", "import sys, time; print('ran', *sys.argv[1:], flush=True); time.sleep(0.2)"]
SLOW_CLI = [sys.executable, "-c", "import time; time.sleep(30)"]


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    shutil.copy(REPO / "config.yaml", root / "config.yaml")
    (root / ".env").write_text("# keys\nGEMINI_API_KEY=abcdefgh12345678\nPIXABAY_API_KEY=\n", encoding="utf-8")
    return root


def _wait(predicate: Any, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


# ------------------------------------------------------------ .env
def test_env_summary_never_returns_a_secret_in_full(tmp_path: Path) -> None:
    root = _root(tmp_path)
    keys = {k["name"]: k for k in setup_io.env_summary(root / ".env")}
    assert keys["GEMINI_API_KEY"]["set"] is True and keys["GEMINI_API_KEY"]["preview"] == "ends in 5678"
    assert "abcdefgh12345678" not in str(keys)
    assert keys["PIXABAY_API_KEY"]["set"] is False


def test_write_env_updates_appends_and_keeps_comments(tmp_path: Path) -> None:
    env_path = _root(tmp_path) / ".env"
    setup_io.write_env(env_path, {"PIXABAY_API_KEY": "pix-1", "SMTP_APP_PASSWORD": 'a b"c#d'})
    text = env_path.read_text(encoding="utf-8")
    assert text.startswith("# keys\n")
    values = dotenv_values(env_path)
    assert values["PIXABAY_API_KEY"] == "pix-1" and values["SMTP_APP_PASSWORD"] == 'a b"c#d'
    assert values["GEMINI_API_KEY"] == "abcdefgh12345678"


@pytest.mark.parametrize("bad", [{"NOT_OURS": "x"}, {"GEMINI_API_KEY": "line\nbreak"}])
def test_write_env_refuses_unknown_names_and_line_breaks(tmp_path: Path, bad: dict[str, str]) -> None:
    env_path = _root(tmp_path) / ".env"
    before = env_path.read_text(encoding="utf-8")
    with pytest.raises(setup_io.SetupError):
        setup_io.write_env(env_path, bad)
    assert env_path.read_text(encoding="utf-8") == before


def test_youtube_client_file_is_checked_and_linked_in_env(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(setup_io.SetupError):
        setup_io.save_youtube_client(root, root / ".env", '{"web": {}}')
    target = setup_io.save_youtube_client(root, root / ".env", '{"installed": {"client_id": "x"}}')
    assert target.is_file() and dotenv_values(root / ".env")["YOUTUBE_CLIENT_SECRET_PATH"] == str(target)


# ------------------------------------------------------------ config.yaml
def test_config_update_keeps_comments_and_validates_first(tmp_path: Path) -> None:
    path = _root(tmp_path) / "config.yaml"
    cfg = setup_io.update_config(path, {"dry_run": False, "slots": ["09:00", "18:00"], "instagram_enabled": True})
    assert cfg.dry_run is False and cfg.platforms.instagram.enabled is True
    text = path.read_text(encoding="utf-8")
    assert "# reels-bot settings" in text and 'slots: ["09:00", "18:00"]    # audience time zone' in text
    with pytest.raises(setup_io.SetupError):
        setup_io.update_config(path, {"slots": ["25:99"]})
    with pytest.raises(setup_io.SetupError):
        setup_io.update_config(path, {"gemini_api_key": "x"})
    assert path.read_text(encoding="utf-8") == text  # a bad change leaves the file alone


# ------------------------------------------------------------ jobs
def test_job_runs_the_cli_and_keeps_its_output(tmp_path: Path) -> None:
    runner = JobRunner(tmp_path, tmp_path / "jobs", cli=FAKE_CLI)
    job = runner.start("produce", count=2)
    _wait(lambda: not job.running)
    row = runner.snapshot()[0]
    assert row["exit_code"] == 0 and "ran produce --count 2" in row["log"] and row["detail"] == "2 videos"


def test_job_refuses_duplicates_bad_counts_and_unknown_kinds(tmp_path: Path) -> None:
    runner = JobRunner(tmp_path, tmp_path / "jobs", cli=SLOW_CLI)
    job = runner.start("publish-due")
    try:
        with pytest.raises(JobError):
            runner.start("publish-due")
        with pytest.raises(JobError):
            runner.start("produce", count=99)
        with pytest.raises(JobError):
            runner.start("rm -rf")
    finally:
        runner.stop(job.id)
    _wait(lambda: not job.running)
    assert runner.snapshot()[0]["stopped"] is True


# ------------------------------------------------------------ sign-in
def test_signin_waits_for_the_pasted_address_then_saves() -> None:
    signin = SignIn()
    got: list[str] = []
    signin.start("instagram", lambda ask: got.append(ask("Open this URL:\nhttps://example.com/oauth?x=1")))
    _wait(lambda: signin.state.status == "waiting")
    assert signin.state.link == "https://example.com/oauth?x=1"
    with pytest.raises(SignInError):
        signin.start("facebook", lambda ask: None)  # one at a time
    signin.answer("https://localhost/?code=abc")
    _wait(lambda: signin.state.status == "done")
    assert got == ["https://localhost/?code=abc"]


def test_signin_cancel_and_errors_are_reported() -> None:
    signin = SignIn()
    signin.start("instagram", lambda ask: ask("https://x.test/") and None)
    _wait(lambda: signin.state.status == "waiting")
    signin.cancel()
    _wait(lambda: signin.state.status == "error")
    assert signin.state.message == "Cancelled"


# ------------------------------------------------------------ schedule
def test_schedule_status_reads_tasks_and_hides_never_ran_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schedule.sys, "platform", "win32")
    rows = (
        '[{"name":"produce","state":"Ready","last_run":"1999-11-30T00:00:00","last_result":267011,'
        '"next_run":"2026-12-24T01:00:00+05:30"}]'
    )

    def fake_run(*_a: Any, **_k: Any) -> Any:
        return type("Done", (), {"stdout": rows})()

    status = schedule.task_status(run=fake_run)
    task = status["tasks"][0]
    assert task["name"] == "produce" and task["last_run"] is None and task["next_run"].startswith("2026-12-24")


def test_switching_the_schedule_runs_the_installer_as_admin(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    schedule.switch_schedule(tmp_path, True, "01:00", launch=lambda cmd, **_k: calls.append(cmd))
    command = calls[0][-1]
    assert "-Verb RunAs" in command and "install_tasks.ps1" in command and "-ProduceTime 01:00" in command
    schedule.switch_schedule(tmp_path, False, "01:00", launch=lambda cmd, **_k: calls.append(cmd))
    assert "-Uninstall" in calls[1][-1]
    with pytest.raises(ValueError):
        schedule.switch_schedule(tmp_path, True, "1; Remove-Item", launch=lambda cmd, **_k: None)


# ------------------------------------------------------------ routes
def _admin_client(env: Env, tmp_path: Path) -> tuple[TestClient, Admin, list[str]]:
    root = _root(tmp_path)
    rebuilt: list[str] = []

    def rebuild() -> Any:
        rebuilt.append("yes")
        return env.app()

    admin = Admin(
        root=root,
        jobs=JobRunner(root, root / "jobs", cli=FAKE_CLI),
        signin=SignIn(),
        rebuild=rebuild,
        run_doctor=lambda _root, _online: [],
        schedule_status=lambda: {"supported": True, "tasks": []},
        switch_schedule=lambda *_a: None,
    )
    client = TestClient(create_app(env.app(), TOKEN, admin=admin), base_url="http://127.0.0.1")
    return client, admin, rebuilt


def test_admin_changes_need_the_token(env: Env, tmp_path: Path) -> None:
    client, _admin, _ = _admin_client(env, tmp_path)
    for path, body in [
        ("/api/setup/env", {"values": {"PIXABAY_API_KEY": "x"}}),
        ("/api/setup/config", {"changes": {"dry_run": False}}),
        ("/api/jobs/produce", {"count": 1}),
        ("/api/signin/youtube", None),
        ("/api/schedule/on", None),
    ]:
        assert client.post(path, json=body).status_code == 403, path


def test_admin_routes_save_settings_and_reload_the_bot(env: Env, tmp_path: Path) -> None:
    client, admin, rebuilt = _admin_client(env, tmp_path)
    auth = {TOKEN_HEADER: TOKEN}
    keys = client.get("/api/setup/env").json()
    assert "abcdefgh12345678" not in str(keys)
    saved = client.post("/api/setup/env", json={"values": {"PIXABAY_API_KEY": "pixabay-key-9999"}}, headers=auth)
    assert saved.status_code == 200 and "pixabay-key-9999" not in saved.text
    cfg = client.post("/api/setup/config", json={"changes": {"posts_per_day": 2}}, headers=auth).json()
    assert cfg["posts_per_day"] == 2 and rebuilt == ["yes", "yes"]
    bad = client.post("/api/setup/config", json={"changes": {"slots": ["nope"]}}, headers=auth)
    assert bad.status_code == 422
    assert client.post("/api/signin/youtube", headers=auth).status_code == 422  # no client file yet
    jobs = client.post("/api/jobs/cleanup", json={}, headers=auth).json()
    assert jobs[0]["kind"] == "cleanup"
    _wait(lambda: not admin.jobs.jobs[0].running)
    assert client.get("/api/setup/health").json() == {"checks": []}
    assert client.post("/api/schedule/on", headers=auth).json() == {"started": True}
