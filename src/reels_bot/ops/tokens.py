"""Token storage (FR-TOK-1, NFR-6). Tokens are never printed or logged."""

from __future__ import annotations

import getpass
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from reels_bot.ops.proc import NO_WINDOW


def restrict_to_owner(path: Path) -> None:
    """Make a token file readable only by the current user account."""
    if os.name == "nt":
        user = os.environ.get("USERNAME") or getpass.getuser()
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            check=False,
            creationflags=NO_WINDOW,
        )
    else:
        path.chmod(0o600)


class TokenStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, name: str) -> Path:
        return self.directory / f"{name}.json"

    def load(self, name: str) -> dict[str, Any] | None:
        path = self.path(name)
        if not path.exists():
            return None
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def save(self, name: str, data: dict[str, Any]) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        restrict_to_owner(tmp)
        tmp.replace(path)
        restrict_to_owner(path)
        return path

    def exists(self, name: str) -> bool:
        return self.path(name).exists()


def expires_at_from(expires_in: int | float | None, now: datetime | None = None) -> str | None:
    if not expires_in:
        return None
    return ((now or datetime.now(UTC)) + timedelta(seconds=float(expires_in))).isoformat()


def days_left(expires_at: str | None, now: datetime | None = None) -> float | None:
    if not expires_at:
        return None
    end = datetime.fromisoformat(expires_at)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return (end - (now or datetime.now(UTC))).total_seconds() / 86400
