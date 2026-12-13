"""Shared HTTP client: timeouts, retries with backoff and jitter, call logging (section 6)."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx

from reels_bot.ops.log import external_call

if TYPE_CHECKING:
    from reels_bot.db.repo import Repo

NORMAL_TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 600.0
MAX_RETRIES = 3
USER_AGENT = "reels-bot/0.1 (+https://github.com)"


class HttpError(RuntimeError):
    def __init__(self, status_code: int, message: str, body: Any = None) -> None:
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.body = body


def is_retryable(status: int) -> bool:
    return status == 429 or 500 <= status < 600


def backoff_delay(attempt: int, base: float = 1.0, cap: float = 60.0) -> float:
    """Exponential backoff with full jitter."""
    return float(random.uniform(0, min(cap, base * (2**attempt))))


class HttpClient:
    def __init__(
        self,
        repo: Repo | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = MAX_RETRIES,
    ) -> None:
        self.repo = repo
        self.sleep = sleep
        self.max_retries = max_retries
        self._client = httpx.Client(
            transport=transport,
            timeout=NORMAL_TIMEOUT_S,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def request(
        self,
        service: str,
        name: str,
        method: str,
        url: str,
        *,
        upload: bool = False,
        daily_limit: int | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        timeout = UPLOAD_TIMEOUT_S if upload else NORMAL_TIMEOUT_S
        attempt = 0
        while True:
            with external_call(self.repo, service, name, daily_limit) as rec:
                try:
                    response = self._client.request(method, url, timeout=timeout, **kwargs)
                except httpx.TransportError as exc:
                    rec.status = type(exc).__name__
                    if attempt >= self.max_retries:
                        raise
                    response = None
                if response is not None:
                    rec.status = response.status_code
            if response is not None and response.status_code < 400:
                return response
            if response is not None and not is_retryable(response.status_code):
                raise HttpError(response.status_code, _short(response), _json_or_text(response))
            if attempt >= self.max_retries:
                assert response is not None
                raise HttpError(response.status_code, _short(response), _json_or_text(response))
            self.sleep(backoff_delay(attempt))
            attempt += 1

    def get_json(self, service: str, name: str, url: str, **kwargs: Any) -> Any:
        return self.request(service, name, "GET", url, **kwargs).json()


def _json_or_text(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text[:2000]


def _short(response: httpx.Response) -> str:
    body = _json_or_text(response)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            return str(err.get("message") or err)[:300]
        return str(err)[:300]
    return str(body)[:300]
