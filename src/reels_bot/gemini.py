"""Gemini API client (free tier only, C-1). Uses the google-genai SDK."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx

from reels_bot.http import MAX_RETRIES, backoff_delay, is_retryable
from reels_bot.ops.log import QuotaExceeded, external_call

if TYPE_CHECKING:
    from reels_bot.db.repo import Repo


class LLMError(RuntimeError):
    pass


class QuotaExhausted(LLMError, QuotaExceeded):
    """The free tier's daily request limit is used up; nothing works again until it resets."""


def is_daily_quota(exc: Any) -> bool:
    """A 429 that names a per-day limit (per-minute limits clear on their own, so those are retried)."""
    if int(getattr(exc, "code", 0) or 0) != HTTPStatus.TOO_MANY_REQUESTS:
        return False
    text = f"{getattr(exc, 'message', '')} {getattr(exc, 'details', '')}".lower()
    return "perday" in text or "per day" in text


def parse_json_text(text: str) -> Any:
    """Parse model output as JSON, tolerating ```json fences."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise LLMError(f"model did not return JSON: {exc}") from exc


class GeminiClient:
    SERVICE = "gemini"

    def __init__(
        self, api_key: str, repo: Repo | None, daily_limit: int, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self.repo = repo
        self.daily_limit = daily_limit
        self.sleep = sleep

    def _call(self, name: str, fn: Callable[[], Any]) -> Any:
        from google.genai import errors

        attempt = 0
        while True:
            try:
                with external_call(self.repo, self.SERVICE, name, self.daily_limit) as rec:
                    try:
                        result = fn()
                    except errors.APIError as exc:
                        rec.status = exc.code
                        raise
                    rec.status = 200
                    return result
            except errors.APIError as exc:
                if is_daily_quota(exc):
                    raise QuotaExhausted(f"Gemini {name}: daily free limit used up: {exc.message}") from exc
                if not is_retryable(int(exc.code or 0)) or attempt >= MAX_RETRIES:
                    raise LLMError(f"Gemini {name} failed: {exc.code} {exc.message}") from exc
                self.sleep(backoff_delay(attempt, base=4.0))
                attempt += 1
            except httpx.TransportError as exc:  # dropped connection, timeout: worth a retry
                if attempt >= MAX_RETRIES:
                    raise LLMError(f"Gemini {name} failed: {type(exc).__name__}: {exc}") from exc
                self.sleep(backoff_delay(attempt, base=4.0))
                attempt += 1

    def generate_json(self, model: str, prompt: str, schema: dict[str, Any], images: list[bytes] | None = None) -> Any:
        from google.genai import types

        contents: list[Any] = [prompt]
        for image in images or []:
            contents.append(types.Part.from_bytes(data=image, mime_type="image/jpeg"))
        config = types.GenerateContentConfig(
            response_mime_type="application/json", response_json_schema=schema, temperature=0.7
        )
        response = self._call(
            f"generate:{model}",
            lambda: self._client.models.generate_content(model=model, contents=contents, config=config),
        )
        return parse_json_text(response.text or "")

    def embed(self, model: str, text: str) -> list[float]:
        response = self._call(f"embed:{model}", lambda: self._client.models.embed_content(model=model, contents=text))
        return [float(v) for v in response.embeddings[0].values]

    def list_models(self) -> list[str]:
        models = self._call("list_models", lambda: list(self._client.models.list()))
        return [str(m.name).removeprefix("models/") for m in models]
