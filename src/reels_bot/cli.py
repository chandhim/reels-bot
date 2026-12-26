"""reels-bot command-line interface (section 8.3)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import typer

from reels_bot.config import ConfigError, Settings, load_settings
from reels_bot.db.repo import Repo
from reels_bot.ops.log import log_event, setup_logging
from reels_bot.ops.scheduler import LockBusy, file_lock

app = typer.Typer(add_completion=False, help="Automated AI-tool Shorts/Reels pipeline.")
auth_app = typer.Typer(add_completion=False, help="One-time sign-in for each platform.")
app.add_typer(auth_app, name="auth")

T = TypeVar("T")
PRODUCTION_LOCK = "produce"  # produce, run-once and retry all change the same videos
LOCK_POLL_S = 3.0


def project_root() -> Path:
    return Path(os.environ.get("REELS_BOT_HOME", Path.cwd())).resolve()


def _settings() -> Settings:
    try:
        settings = load_settings(project_root())
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc
    settings.paths.ensure()
    setup_logging(settings.paths.logs)
    return settings


def _app_for(settings: Settings):  # type: ignore[no-untyped-def]
    from reels_bot.app import App
    from reels_bot.services import build_services

    repo = Repo.open(settings.paths.db)
    services = build_services(settings, repo)
    services.progress.echo = typer.echo
    return App(services)


def _locked(settings: Settings, name: str, fn: Callable[[], T], *, wait: bool = False) -> T:
    announced = False
    while True:
        try:
            with file_lock(settings.paths.locks / f"{name}.lock"):
                return fn()
        except LockBusy as exc:
            if not wait:
                log_event("lock_busy", command=name)
                typer.echo(f"Skipped: {exc}")
                raise typer.Exit(0) from exc
        if not announced:
            typer.echo("Waiting for the current run to finish...")
            announced = True
        time.sleep(LOCK_POLL_S)


@app.command()
def doctor(online: bool = typer.Option(False, help="Also check Gemini model IDs over the network.")) -> None:
    """Check Python, Node, FFmpeg, espeak-ng, Playwright, config, keys and tokens."""
    from reels_bot.doctor import run_doctor

    results = run_doctor(project_root(), online=online)
    failed = 0
    for check in results:
        mark = "OK  " if check.ok else ("FAIL" if check.required else "WARN")
        color = typer.colors.GREEN if check.ok else (typer.colors.RED if check.required else typer.colors.YELLOW)
        typer.secho(f"[{mark}] {check.name}" + (f"  ({check.detail})" if check.detail else ""), fg=color)
        if not check.ok and check.fix:
            typer.echo(f"       fix: {check.fix}")
        failed += int(not check.ok and check.required)
    typer.echo(f"\n{failed} problem(s) to fix." if failed else "\nAll required checks passed.")
    raise typer.Exit(1 if failed else 0)


@auth_app.command("youtube")
def auth_youtube() -> None:
    """Sign in to YouTube (installed-app OAuth) and save the refresh token."""
    from reels_bot.ops.tokens import TokenStore
    from reels_bot.publish.youtube import auth_youtube as run

    settings = _settings()
    if not settings.secrets.youtube_client_secret_path:
        typer.secho("Set YOUTUBE_CLIENT_SECRET_PATH in .env first.", fg=typer.colors.RED)
        raise typer.Exit(2)
    run(settings.secrets.youtube_client_secret_path, TokenStore(settings.paths.tokens))
    typer.echo("YouTube sign-in saved.")


def _meta_ids(settings: Settings) -> tuple[str, str, str]:
    s = settings.secrets
    app_id = s.instagram_app_id or s.meta_app_id
    secret = s.instagram_app_secret or s.meta_app_secret
    if not app_id or not secret:
        typer.secho(
            "Set INSTAGRAM_APP_ID / INSTAGRAM_APP_SECRET (or META_APP_ID / META_APP_SECRET) in .env.",
            fg=typer.colors.RED,
        )
        raise typer.Exit(2)
    return app_id, secret, s.meta_redirect_uri


@auth_app.command("instagram")
def auth_instagram() -> None:
    """Sign in with Instagram Login and save a long-lived token."""
    from reels_bot.http import HttpClient
    from reels_bot.ops.meta_auth import auth_instagram as run
    from reels_bot.ops.tokens import TokenStore

    settings = _settings()
    app_id, secret, redirect = _meta_ids(settings)
    run(
        HttpClient(),
        TokenStore(settings.paths.tokens),
        app_id,
        secret,
        redirect,
        lambda msg: typer.prompt(msg),
    )
    typer.echo("Instagram sign-in saved.")


@auth_app.command("facebook")
def auth_facebook() -> None:
    """Sign in with Facebook Login and save the Page access token."""
    from reels_bot.http import HttpClient
    from reels_bot.ops.meta_auth import auth_facebook as run
    from reels_bot.ops.tokens import TokenStore

    settings = _settings()
    page_id = settings.config.platforms.facebook.page_id
    if not page_id:
        typer.secho("Set platforms.facebook.page_id in config.yaml first.", fg=typer.colors.RED)
        raise typer.Exit(2)
    app_id = settings.secrets.meta_app_id
    secret = settings.secrets.meta_app_secret
    redirect = settings.secrets.meta_redirect_uri
    if not app_id or not secret:
        typer.secho("Set META_APP_ID and META_APP_SECRET in .env first.", fg=typer.colors.RED)
        raise typer.Exit(2)
    run(
        HttpClient(),
        TokenStore(settings.paths.tokens),
        app_id,
        secret,
        redirect,
        page_id,
        lambda msg: typer.prompt(msg),
    )
    typer.echo("Facebook Page sign-in saved.")


@app.command()
def produce(
    count: int | None = typer.Option(None, "--count", help="Videos to make (default: next day's slots + 1)."),
) -> None:
    """Run ideas through to the queue."""
    settings = _settings()

    def run() -> None:
        from reels_bot.http import HttpClient
        from reels_bot.ops.meta_auth import refresh_meta_tokens
        from reels_bot.ops.tokens import TokenStore

        bot = _app_for(settings)
        refresh_meta_tokens(HttpClient(bot.repo), TokenStore(settings.paths.tokens), bot.s.alerter)
        videos = bot.produce(count)
        bot.cleanup()
        if not videos:
            typer.echo("No video was made: the queue is already full or no usable ideas were found.")

    _locked(settings, PRODUCTION_LOCK, run)


@app.command()
def retry(video_ids: list[int] = typer.Argument(..., help="Video ids to restart.")) -> None:
    """Restart failed, rejected or interrupted videos and run them through to the queue."""
    settings = _settings()

    def run() -> None:
        _app_for(settings).retry(video_ids)

    _locked(settings, PRODUCTION_LOCK, run, wait=True)


@app.command()
def make(
    idea_ids: list[int] = typer.Argument(..., help="Idea ids: 1, or 2-3 for formats that compare tools."),
    fmt: str = typer.Option("tool_spotlight", "--format", help="Video format."),
    voice: str | None = typer.Option(None, "--voice", help="A voice from config.yaml (default: next in turn)."),
) -> None:
    """Make one video from ideas you choose."""
    settings = _settings()

    def run() -> None:
        try:
            _app_for(settings).make(idea_ids, fmt, voice)
        except ValueError as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(2) from exc

    _locked(settings, PRODUCTION_LOCK, run, wait=True)


@app.command()
def publish(video_id: int = typer.Argument(..., help="Queued video to post now.")) -> None:
    """Post one queued video now, whatever its slot."""
    settings = _settings()

    def run() -> None:
        try:
            results = _app_for(settings).publish(video_id)
        except ValueError as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(2) from exc
        for platform, outcome in results.items():
            typer.echo(f"{platform}: {outcome}")
        if "failed" in results.values():
            raise typer.Exit(1)

    _locked(settings, "publish-due", run, wait=True)


@app.command("publish-due")
def publish_due() -> None:
    """Post queued videos whose slot has passed (at most one per run)."""
    settings = _settings()

    def run() -> None:
        video = _app_for(settings).publish_due()
        typer.echo(f"video {video.id}: {video.state}" if video else "Nothing due.")

    _locked(settings, "publish-due", run)


@app.command("run-once")
def run_once(
    publish_now: bool = typer.Option(False, "--publish-now", help="Post the video straight away."),
    sample: Path | None = typer.Option(None, "--sample", help="Post this existing MP4 instead of making one."),
    title: str = typer.Option("Testing my AI tools channel", help="Title for --sample."),
) -> None:
    """Make one video and post it straight away; used for the first live test."""
    settings = _settings()

    def run() -> None:
        bot = _app_for(settings)
        if sample is not None:
            if not publish_now:
                typer.echo("--sample needs --publish-now")
                raise typer.Exit(2)
            for platform, outcome in bot.publish_sample(sample, title, "Test upload from reels-bot.").items():
                typer.echo(f"{platform}: {outcome}")
            return
        video, results = bot.run_once(publish_now)
        if video is None:
            typer.echo("No video was made; see `reels-bot status` and the logs.")
            raise typer.Exit(1)
        typer.echo(f"video {video.id}: {video.state}" + (f" ({video.reject_reason})" if video.reject_reason else ""))
        for platform, outcome in results.items():
            typer.echo(f"{platform}: {outcome}")

    _locked(settings, PRODUCTION_LOCK, run)


@app.command("collect-stats")
def collect_stats_cmd() -> None:
    """Pull 48-hour and 7-day stats."""
    settings = _settings()
    count = _locked(settings, "collect-stats", lambda: _app_for(settings).collect_stats())
    typer.echo(f"Collected {count} stat snapshot(s).")


@app.command()
def status() -> None:
    """Show the queue, recent posts, pause state and today's API usage."""
    settings = _settings()
    report = _app_for(settings).status()
    typer.secho(
        "Publishing: " + (f"PAUSED ({report.pause_reason})" if report.paused else "running"),
        fg=typer.colors.RED if report.paused else typer.colors.GREEN,
    )
    typer.echo(f"Mode: {'dry run' if settings.config.dry_run else 'live'}")
    typer.echo("\nQueue:")
    for v in report.queue:
        typer.echo(
            f"  video {v.id} [{v.format}] slot {v.slot_at:%Y-%m-%d %H:%M} UTC" if v.slot_at else f"  video {v.id}"
        )
    if not report.queue:
        typer.echo("  (empty)")
    typer.echo("\nIn progress / failed:")
    for v in report.in_progress:
        typer.echo(
            f"  video {v.id}: {v.state} (attempts {v.attempts})" + (f" - {v.last_error[:150]}" if v.last_error else "")
        )
    if not report.in_progress:
        typer.echo("  (none)")
    typer.echo("\nLast 10 posts:")
    for when, platform, vid, url in report.recent_posts:
        typer.echo(f"  {when}  {platform:<9} video {vid}  {url}")
    if not report.recent_posts:
        typer.echo("  (none)")
    typer.echo("\nRecent rejects:")
    for vid, reason in report.recent_rejects:
        typer.echo(f"  video {vid}: {reason[:200]}")
    if not report.recent_rejects:
        typer.echo("  (none)")
    typer.echo("\nAPI usage today (calls / errors):")
    for service, calls, errors in report.usage:
        typer.echo(f"  {service:<12} {calls:>5} / {errors}")
    if not report.usage:
        typer.echo("  (none)")


@app.command()
def resume() -> None:
    """Lift a policy pause."""
    settings = _settings()
    lifted = _app_for(settings).resume()
    typer.echo("Publishing resumed." if lifted else "Publishing was not paused.")


@app.command("import-history")
def import_history_cmd(folder: Path = typer.Argument(..., help="Folder of the other reels-bot copy.")) -> None:
    """Copy posted videos from another copy of reels-bot, so their tools are not covered again."""
    from reels_bot.ops.history_import import import_history

    settings = _settings()
    try:
        added = import_history(Repo.open(settings.paths.db), folder / "data" / "reels.db")
    except ValueError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(2) from exc
    typer.echo(f"Imported {len(added)} posted video(s).")


@app.command()
def cleanup() -> None:
    """Delete work folders 7 days after posting."""
    settings = _settings()
    typer.echo(f"Removed {_app_for(settings).cleanup()} work folder(s).")


@app.command("add-music")
def add_music() -> None:
    """Add six starter background tracks (made on this computer, free of any rights) to assets/music/."""
    from reels_bot.render.starter_music import add_starter_music

    made = add_starter_music(_settings().paths.music)
    typer.echo(f"Added {len(made)} track(s) to assets/music/." if made else "The starter tracks are already there.")


@app.command()
def dashboard(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address (default: localhost only)."),
    port: int = typer.Option(8765, "--port", help="Port to listen on."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open a browser tab automatically."),
) -> None:
    """Launch the local web admin dashboard."""
    from reels_bot.dashboard import DashboardData, serve_dashboard

    settings = _settings()
    repo = Repo.open(settings.paths.db)
    data = DashboardData(settings, repo)
    typer.echo(f"Starting reels-bot Admin Dashboard at http://{host}:{port}  (Ctrl+C to stop)")
    serve_dashboard(data, host=host, port=port, open_browser=not no_open)


if __name__ == "__main__":  # pragma: no cover
    app()
