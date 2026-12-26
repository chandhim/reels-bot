"""Threaded stdlib HTTP server for the reels-bot local admin dashboard."""

from __future__ import annotations

import json
import mimetypes
import re
import webbrowser
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from reels_bot.dashboard.controls import ControlRoutes
from reels_bot.dashboard.data import DashboardData
from reels_bot.dashboard.jobs import JobRunner
from reels_bot.dashboard.setup import SetupRoutes

UI_PATH = Path(__file__).resolve().parent / "ui.html"
SCRIPTS = {f"/{name}": UI_PATH.with_name(name) for name in ("live.js", "controls.js", "setup.js")}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
PRODUCTION_COMMANDS = {"produce", "run-once"}
_VIDEO_DETAIL_RE = re.compile(r"^/api/videos/(\d+)$")
_MEDIA_RE = re.compile(r"^/media/(\d+)/(\d+)$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK_SIZE = 65536
MAX_BODY_BYTES = 1_048_576


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        data: DashboardData,
        *,
        on_shutdown: Callable[[], None] | None = None,
        jobs: JobRunner | None = None,
    ) -> None:
        self.data = data
        self.on_shutdown = on_shutdown
        self.jobs = jobs or JobRunner(data.settings.paths.root)
        self.controls = ControlRoutes(data, self.jobs)
        self.setup = SetupRoutes(data)
        super().__init__(server_address, _DashboardHandler)


class _DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean for CLI usage and automated tests.
        return

    # ----------------------------------------------------------------- helpers
    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: HTTPStatus = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(raw, "application/json; charset=utf-8", status=status)

    def _is_own_page(self) -> bool:
        """Refuse other websites: they can reach this address through the user's browser."""
        host = self.headers.get("Host") or ""
        if str(self.server.server_address[0]) in LOOPBACK and urlparse(f"//{host}").hostname not in LOOPBACK:
            return False
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).netloc == host

    def _refuse_other_sites(self) -> bool:
        if self._is_own_page():
            return False
        # Windows cuts the connection, losing the answer, if a request's body is left unread. It is not looked at.
        length = int(self.headers.get("Content-Length") or "0")
        if 0 < length <= MAX_BODY_BYTES:
            self.rfile.read(length)
        self._send_json({"ok": False, "error": "Request came from another site"}, status=HTTPStatus.FORBIDDEN)
        return True

    def _refuse_remote_setup(self, route: str) -> bool:
        """Keys and sign-in stay on this computer, even when the dashboard is opened to the network."""
        if not route.startswith("/api/setup") or self.client_address[0] in LOOPBACK:
            return False
        self._send_json({"ok": False, "error": "Setup only works on this computer"}, status=HTTPStatus.FORBIDDEN)
        return True

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _stream_media(self, path: Path) -> None:
        size = path.stat().st_size
        mime, _ = mimetypes.guess_type(path.name)
        content_type = mime or "application/octet-stream"
        range_header = self.headers.get("Range")

        start = 0
        end = size - 1
        status = HTTPStatus.OK

        if range_header:
            match = _RANGE_RE.match(range_header.strip())
            if match:
                raw_start, raw_end = match.groups()
                if raw_start:
                    start = int(raw_start)
                    end = int(raw_end) if raw_end else size - 1
                elif raw_end:
                    suffix = int(raw_end)
                    start = max(0, size - suffix)
                    end = size - 1
                if start >= size or end < start:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = HTTPStatus.PARTIAL_CONTENT

        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "private, max-age=300")
        self.end_headers()

        try:
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(_CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    # ------------------------------------------------------------------ routes
    def do_GET(self) -> None:
        if self._refuse_other_sites():
            return
        parsed = urlparse(self.path)
        route = parsed.path
        qs = parse_qs(parsed.query)

        def q1(name: str) -> str | None:
            vals = qs.get(name)
            return vals[0] if vals else None

        def qint(name: str, default: int, *, lo: int = 1, hi: int = 500) -> int:
            raw = q1(name)
            if not raw:
                return default
            try:
                return max(lo, min(hi, int(raw)))
            except ValueError:
                return default

        try:
            if route in {"/", "/index.html"}:
                html = UI_PATH.read_bytes()
                self._send_bytes(html, "text/html; charset=utf-8")
                return

            if route in SCRIPTS:
                self._send_bytes(SCRIPTS[route].read_bytes(), "text/javascript; charset=utf-8")
                return

            if self._refuse_remote_setup(route):
                return

            if reply := self.server.controls.get(route) or self.server.setup.get(route):
                self._send_json(*reply)
                return

            if route == "/api/overview":
                payload = self.server.data.overview()
                payload["system"]["desktop_mode"] = self.server.on_shutdown is not None
                self._send_json(payload)
                return

            if route == "/api/videos":
                videos = self.server.data.list_videos(
                    state=q1("state"),
                    fmt=q1("format"),
                    query=q1("q"),
                    limit=qint("limit", 100),
                )
                self._send_json({"videos": videos})
                return

            if match := _VIDEO_DETAIL_RE.match(route):
                detail = self.server.data.video_detail(int(match.group(1)))
                if detail is None:
                    self._send_json({"error": "Video not found"}, status=HTTPStatus.NOT_FOUND)
                else:
                    self._send_json(detail)
                return

            if route == "/api/ideas":
                ideas = self.server.data.list_ideas(
                    status=q1("status"),
                    source=q1("source"),
                    query=q1("q"),
                    limit=qint("limit", 200),
                )
                self._send_json({"ideas": ideas})
                return

            if route == "/api/posts":
                self._send_json({"posts": self.server.data.list_posts(limit=qint("limit", 100))})
                return

            if route == "/api/logs":
                logs = self.server.data.recent_logs(
                    limit=qint("limit", 200),
                    level=q1("level"),
                    query=q1("q"),
                )
                self._send_json(logs)
                return

            if route == "/api/reports":
                self._send_json({"reports": self.server.data.list_reports()})
                return

            if route == "/api/health-checks":
                self._send_json({"checks": self.server.data.health_checks()})
                return

            if route == "/api/jobs":
                self._send_json({**self.server.jobs.list_jobs(), **self.server.data.progress()})
                return

            if route == "/api/scheduler":
                self._send_json(self.server.data.scheduler_status())
                return

            if match := _MEDIA_RE.match(route):
                path = self.server.data.safe_media_path(int(match.group(1)), int(match.group(2)))
                if path is None:
                    self._send_json({"error": "Asset not found"}, status=HTTPStatus.NOT_FOUND)
                else:
                    self._stream_media(path)
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:  # pragma: no cover - defensive boundary
            self._send_json({"error": f"{type(exc).__name__}: {exc}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        if self._refuse_other_sites():
            return
        route = urlparse(self.path).path
        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        try:
            if self._refuse_remote_setup(route):
                return

            if reply := self.server.controls.post(route, body) or self.server.setup.post(route, body):
                self._send_json(*reply)
                return

            if route == "/api/actions/resume":
                self._send_json(self.server.data.resume_publishing())
                return

            if route == "/api/actions/pause":
                kind = str(body.get("kind", "manual"))
                reason = str(body.get("reason", ""))
                self._send_json(self.server.data.pause_publishing(kind, reason))
                return

            if route == "/api/actions/retry-video":
                ids = body.get("video_ids")
                try:
                    problem = self.server.data.retry_problem(ids) if isinstance(ids, list) else None
                    res = {"ok": False, "error": problem} if problem else self.server.jobs.start("retry", body)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if route == "/api/actions/cleanup":
                self._send_json(self.server.data.cleanup_work())
                return

            if route == "/api/actions/run-job":
                command = str(body.get("command", "")).strip()
                if not command:
                    self._send_json({"ok": False, "error": "command is required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                if command in PRODUCTION_COMMANDS and self.server.data.progress()["progress"]:
                    self._send_json(
                        {"ok": False, "error": "A run is already in progress. Wait for it or stop it first."},
                        status=HTTPStatus.CONFLICT,
                    )
                    return
                try:
                    res = self.server.jobs.start(command, body)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                    return
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT
                self._send_json(res, status=status)
                return

            if route == "/api/actions/cancel-job":
                job_id = str(body.get("job_id", "")).strip()
                if not job_id:
                    self._send_json({"ok": False, "error": "job_id is required"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = self.server.jobs.cancel(job_id)
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                self._send_json(res, status=status)
                return

            if route == "/api/actions/set-dry-run":
                raw_enabled = body.get("dry_run")
                if not isinstance(raw_enabled, bool):
                    self._send_json({"ok": False, "error": "dry_run must be a boolean"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = self.server.data.set_dry_run(raw_enabled)
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                self._send_json(res, status=status)
                return

            if route == "/api/actions/shutdown":
                if self.server.on_shutdown is None:
                    self._send_json(
                        {"ok": False, "error": "Shutdown is only available in desktop app mode"},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                self._send_json({"ok": True, "message": "Shutting down reels-bot Studio..."})
                self.server.on_shutdown()
                return

            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:  # pragma: no cover - defensive boundary
            self._send_json(
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )


def create_server(
    data: DashboardData,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    on_shutdown: Callable[[], None] | None = None,
    jobs: JobRunner | None = None,
) -> DashboardServer:
    return DashboardServer((host, port), data, on_shutdown=on_shutdown, jobs=jobs)


def serve_dashboard(
    data: DashboardData,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    server = create_server(data, host=host, port=port)
    url = f"http://{host}:{server.server_port}"
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
