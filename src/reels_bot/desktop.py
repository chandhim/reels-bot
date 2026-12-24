"""Native desktop app launcher for reels-bot Studio.

Starts the local admin dashboard server on localhost, ensures single-instance
behavior, and opens the UI in a standalone Chromium/Edge app window (with
fallback to the default browser).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from reels_bot.cli import project_root
from reels_bot.config import ConfigError, Settings, load_settings
from reels_bot.dashboard.data import DashboardData
from reels_bot.dashboard.server import DashboardServer, create_server
from reels_bot.db.repo import Repo
from reels_bot.ops.log import setup_logging

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _state_file(settings: Settings) -> Path:
    return settings.paths.locks / "desktop_server.json"


def _is_alive(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/overview", timeout=1.5) as resp:
            return int(resp.status) == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _existing_url(settings: Settings) -> str | None:
    path = _state_file(settings)
    if not path.exists():
        return None
    try:
        info: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        url = str(info.get("url", ""))
    except (OSError, json.JSONDecodeError):
        return None
    if url and _is_alive(url):
        return url
    path.unlink(missing_ok=True)
    return None


def _pick_port(host: str, preferred: int = DEFAULT_PORT) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    return 0


def find_app_browser() -> str | None:
    """Locate Microsoft Edge or Google Chrome for native --app window mode."""
    candidates: list[str | Path] = []
    if os.name == "nt":
        for env_var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.environ.get(env_var)
            if not base:
                continue
            root = Path(base)
            candidates.extend(
                [
                    root / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                    root / "Google" / "Chrome" / "Application" / "chrome.exe",
                    root / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                ]
            )
    else:
        candidates.extend(["google-chrome", "chromium", "chromium-browser", "microsoft-edge"])

    for item in candidates:
        if isinstance(item, Path):
            if item.is_file():
                return str(item)
        else:
            found = shutil.which(item)
            if found:
                return found
    return None


def launch_window(url: str, profile_dir: Path) -> subprocess.Popen[bytes] | None:
    """Open the dashboard as a standalone desktop window, or fall back to browser."""
    browser = find_app_browser()
    if browser:
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            browser,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1360,860",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    webbrowser.open(url)
    return None


def _show_error(message: str) -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, "reels-bot Studio", 0x10)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def run_desktop(
    *,
    root: Path | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_window: bool = True,
) -> int:
    """Boot the local Studio desktop application."""
    home = (root or project_root()).resolve()
    try:
        settings = load_settings(home)
    except ConfigError as exc:
        _show_error(f"Configuration error:\n\n{exc}")
        return 2

    settings.paths.ensure()
    setup_logging(settings.paths.logs, console=False)

    # Single-instance check: if Studio is already running, just open its window.
    running_url = _existing_url(settings)
    if running_url:
        if open_window:
            launch_window(running_url, settings.paths.data / "studio_profile")
        return 0

    repo = Repo.open(settings.paths.db)
    data = DashboardData(settings, repo)
    actual_port = _pick_port(host, port)

    server_ref: list[DashboardServer] = []

    def request_shutdown() -> None:
        if server_ref:
            threading.Thread(target=server_ref[0].shutdown, daemon=True).start()

    server = create_server(data, host=host, port=actual_port, on_shutdown=request_shutdown)
    server_ref.append(server)
    url = f"http://{host}:{server.server_port}"

    state_path = _state_file(settings)
    state_path.write_text(json.dumps({"pid": os.getpid(), "url": url, "port": server.server_port}), encoding="utf-8")

    proc: subprocess.Popen[bytes] | None = None
    if open_window:
        proc = launch_window(url, settings.paths.data / "studio_profile")
        if proc is not None:

            def _watch_window(p: subprocess.Popen[bytes]) -> None:
                p.wait()
                request_shutdown()

            threading.Thread(target=_watch_window, args=(proc,), daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        state_path.unlink(missing_ok=True)
    return 0


def main() -> None:
    raise SystemExit(run_desktop())


if __name__ == "__main__":  # pragma: no cover
    main()
