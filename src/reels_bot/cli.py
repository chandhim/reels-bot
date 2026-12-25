"""reels-bot command-line interface (section 8.3)."""

from __future__ import annotations

import os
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
    return App(build_services(settings, repo))


def _locked(settings: Settings, name: str, fn: Callable[[], T]) -> T:
    try:
        with file_lock(settings.paths.locks / f"{name}.lock"):
            return fn()
    except LockBusy as exc:
        log_event("lock_busy", command=name)
        typer.echo(f"Skipped: {exc}")
        raise typer.Exit(0) from exc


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
        for v in videos:
            typer.echo(f"video {v.id}: {v.state}" + (f" ({v.reject_reason})" if v.reject_reason else ""))

    _locked(settings, "produce", run)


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

    _locked(settings, "run-once", run)


@app.command()
def dashboard(
    port: int = typer.Option(8765, help="Local port (the dashboard only listens on 127.0.0.1)."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the dashboard in your browser."),
) -> None:
    """Open the local admin dashboard: videos, jobs, keys, settings, sign-in and the schedule."""
    import secrets
    import threading
    import webbrowser

    try:
        import uvicorn

        from reels_bot.dashboard.admin import Admin
        from reels_bot.dashboard.jobs import JobRunner
        from reels_bot.dashboard.server import create_app
        from reels_bot.dashboard.signin import SignIn
    except ImportError as exc:
        typer.secho('The dashboard needs extra packages: pip install -e ".[dashboard]"', fg=typer.colors.RED)
        raise typer.Exit(2) from exc

    url = f"http://127.0.0.1:{port}/"
    if _port_in_use(port):
        typer.echo(f"The dashboard is already running: {url}")
        if open_browser:
            webbrowser.open(url)
        return

    settings = _settings()
    root = project_root()
    admin = Admin(
        root=root,
        jobs=JobRunner(root, settings.paths.logs / "jobs"),
        signin=SignIn(),
        rebuild=lambda: _app_for(load_settings(root)),
    )
    api = create_app(_app_for(settings), secrets.token_urlsafe(24), admin=admin)
    typer.echo(f"Dashboard: {url}")
    typer.echo("Keep this window open while you use reels-bot. Close it (or press Ctrl+C) to stop.")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, [url]).start()
    uvicorn.run(api, host="127.0.0.1", port=port, log_level="warning")


def _port_in_use(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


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


@app.command()
def cleanup() -> None:
    """Delete work folders 7 days after posting."""
    settings = _settings()
    typer.echo(f"Removed {_app_for(settings).cleanup()} work folder(s).")


if __name__ == "__main__":  # pragma: no cover
    app()
