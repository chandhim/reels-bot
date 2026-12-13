"""Structured JSON logging (FR-LOG-1, FR-LOG-2, NFR-6)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from reels_bot.db.repo import Repo

LOG_RETENTION_DAYS = 14
LOGGER_NAME = "reels_bot"

_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),  # Google API keys
    re.compile(r"ya29\.[0-9A-Za-z_\-\.]+"),  # Google OAuth access tokens
    re.compile(r"1//[0-9A-Za-z_\-]{20,}"),  # Google refresh tokens
    re.compile(r"EAA[0-9A-Za-z]{20,}"),  # Meta tokens
    re.compile(r"IG[A-Za-z]{2}[0-9A-Za-z]{30,}"),  # Instagram tokens
    re.compile(r"gh[pousr]_[0-9A-Za-z]{20,}"),  # GitHub tokens
    re.compile(r"\b\d{6,12}:[0-9A-Za-z_\-]{30,}\b"),  # Telegram bot tokens
    re.compile(r"(?i)(bearer\s+)[0-9A-Za-z_\-\.=]{12,}"),
    re.compile(
        r"(?i)((?:access_token|api_key|key|token|secret|password|authorization)[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,}]{6,}"
    ),
]


def scrub(text: str) -> str:
    """Remove anything that looks like a key or token from a log line."""
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return scrub(json.dumps(payload, default=str, ensure_ascii=False))


class DailyFileHandler(logging.Handler):
    """One file per UTC day: logs/YYYY-MM-DD.jsonl."""

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%d")
            line = self.format(record)
            with (self.directory / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:  # pragma: no cover - logging must never crash the app
            self.handleError(record)


def prune_logs(directory: Path, keep_days: int = LOG_RETENTION_DAYS, today: datetime | None = None) -> int:
    today = today or datetime.now(UTC)
    cutoff = (today - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    removed = 0
    for path in directory.glob("*.jsonl"):
        if path.stem < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def setup_logging(log_dir: Path | None, level: int = logging.INFO, console: bool = True) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False
    formatter = JsonFormatter()
    if log_dir is not None:
        file_handler = DailyFileHandler(log_dir)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        prune_logs(log_dir)
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        stream.setLevel(logging.WARNING)
        logger.addHandler(stream)
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log_event(msg: str, level: int = logging.INFO, **fields: Any) -> None:
    get_logger().log(level, msg, extra={"fields": fields})


class QuotaExceeded(RuntimeError):
    """Raised before a call that would exceed a free limit (section 6)."""


class CallRecord:
    def __init__(self) -> None:
        self.status: int | str | None = None


@contextmanager
def external_call(
    repo: Repo | None, service: str, name: str, daily_limit: int | None = None
) -> Iterator[CallRecord]:
    """Count and log one external call: name, duration, status (FR-LOG-2)."""
    if repo is not None and daily_limit is not None and repo.usage_calls(service) >= daily_limit:
        log_event("quota_guard", logging.WARNING, service=service, call=name, limit=daily_limit)
        raise QuotaExceeded(f"{service} daily limit of {daily_limit} calls reached")
    record = CallRecord()
    start = time.perf_counter()
    error = False
    try:
        yield record
        if record.status is None:
            record.status = "ok"
    except Exception as exc:
        error = True
        if record.status is None:
            record.status = getattr(exc, "status_code", None) or type(exc).__name__
        raise
    finally:
        duration_ms = round((time.perf_counter() - start) * 1000)
        if repo is not None:
            repo.usage_incr(service, error=error)
        log_event(
            "external_call",
            logging.WARNING if error else logging.INFO,
            service=service,
            call=name,
            duration_ms=duration_ms,
            status=record.status,
        )
