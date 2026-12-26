"""Configuration loading and validation (FR-CFG-1..3)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ConfigError(Exception):
    """Raised with a human-readable message naming the bad keys."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GeminiConfig(_Strict):
    text_model: str = Field(min_length=1)
    judge_model: str = Field(min_length=1)
    embed_model: str = Field(min_length=1)
    max_calls_per_day: int = Field(default=200, ge=1)


class VoiceConfig(_Strict):
    engine: Literal["kokoro"] = "kokoro"
    lang_code: str = "a"
    voices: list[str] = Field(min_length=1)


class IdeasConfig(_Strict):
    sources: list[Literal["hackernews", "producthunt", "github"]] = Field(min_length=1)
    blocked_categories: list[str] = Field(default_factory=list)
    domain_cooldown_days: int = Field(default=90, ge=0)
    blocklist_domains: list[str] = Field(default_factory=list)


class YouTubeConfig(_Strict):
    enabled: bool = True
    category_id: int = 28


class InstagramConfig(_Strict):
    enabled: bool = False
    share_to_feed: bool = True


class FacebookConfig(_Strict):
    enabled: bool = False
    page_id: str = ""


class PlatformsConfig(_Strict):
    youtube: YouTubeConfig = YouTubeConfig()
    instagram: InstagramConfig = InstagramConfig()
    facebook: FacebookConfig = FacebookConfig()

    def enabled_names(self) -> list[str]:
        names = []
        if self.youtube.enabled:
            names.append("youtube")
        if self.instagram.enabled:
            names.append("instagram")
        if self.facebook.enabled:
            names.append("facebook")
        return names


class QualityConfig(_Strict):
    min_duration_s: float = 15
    max_duration_s: float = 60
    min_recording_share: float = Field(default=0.5, ge=0, le=1)
    gate_min_avg: float = 7
    gate_min_single: float = 5
    duplicate_threshold: float = Field(default=0.85, ge=0, le=1)
    banned_words: list[str] = Field(default_factory=list)


class KillSwitchConfig(_Strict):
    views_drop_pct: float = 70
    max_consecutive_failures: int = 3


class AlertsConfig(_Strict):
    channel: Literal["none", "telegram", "email"] = "none"


class AiLabelConfig(_Strict):
    synthetic_voice_counts_as_ai: bool = True


class BrandConfig(_Strict):
    name: str = Field(default="", max_length=30)  # shown on thumbnails, the opening and the closing card


class AppConfig(_Strict):
    dry_run: bool = True
    review_scripts: bool = False  # hold each new script until a person approves it
    require_approval: bool = False  # hold queued videos until a person approves them
    timezone_local: str = "Asia/Colombo"
    audience_timezone: str = "America/New_York"
    posts_per_day: int = Field(default=1, ge=1, le=2)
    slots: list[str] = Field(min_length=1)
    produce_at: str = "01:00"
    formats: list[Literal["tool_spotlight", "hidden_feature", "three_tools", "tool_vs_tool"]] = Field(
        default=["tool_spotlight"], min_length=1
    )
    gemini: GeminiConfig
    voice: VoiceConfig
    ideas: IdeasConfig
    affiliates: dict[str, str] = Field(default_factory=dict)
    link_in_bio_url: str = ""
    channel_hashtags: list[str] = Field(default_factory=lambda: ["#AITools"])
    brand: BrandConfig = BrandConfig()
    ai_label: AiLabelConfig = AiLabelConfig()
    platforms: PlatformsConfig = PlatformsConfig()
    quality: QualityConfig = QualityConfig()
    killswitch: KillSwitchConfig = KillSwitchConfig()
    alerts: AlertsConfig = AlertsConfig()

    @field_validator("timezone_local", "audience_timezone")
    @classmethod
    def _valid_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {value!r}") from exc
        return value

    @field_validator("slots")
    @classmethod
    def _valid_slots(cls, value: list[str]) -> list[str]:
        for slot in value:
            if not _HHMM.match(slot):
                raise ValueError(f"slot {slot!r} must be HH:MM")
        return sorted(value)

    @field_validator("produce_at")
    @classmethod
    def _valid_produce_at(cls, value: str) -> str:
        if not _HHMM.match(value):
            raise ValueError("must be HH:MM")
        return value


class Secrets(BaseSettings):
    """Secrets from .env / environment. Never logged (NFR-6)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", frozen=True)

    gemini_api_key: str = ""
    pexels_api_key: str = ""
    pixabay_api_key: str = ""
    product_hunt_token: str = ""
    github_token: str = ""
    youtube_client_secret_path: str = ""
    meta_app_id: str = ""
    meta_app_secret: str = ""
    # Instagram Login uses the "Instagram app" ID/secret shown under the app's Instagram product.
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    meta_redirect_uri: str = "https://localhost/"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    smtp_user: str = ""
    smtp_app_password: str = ""
    alert_email_to: str = ""
    supabase_url: str = ""
    supabase_key: str = ""


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def db(self) -> Path:
        return self.data / "reels.db"

    @property
    def tokens(self) -> Path:
        return self.data / "tokens"

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    @property
    def reports(self) -> Path:
        return self.data / "reports"

    @property
    def locks(self) -> Path:
        return self.data / "locks"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def music(self) -> Path:
        return self.root / "assets" / "music"

    @property
    def remotion(self) -> Path:
        return self.root / "remotion"

    def work_dir(self, video_id: int) -> Path:
        return self.work / str(video_id)

    def ensure(self) -> None:
        for path in (self.data, self.tokens, self.logs, self.reports, self.locks, self.work, self.music):
            path.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class Settings:
    config: AppConfig
    secrets: Secrets
    paths: Paths


def _format_validation(source: str, exc: ValidationError) -> str:
    lines = [f"Invalid settings in {source}:"]
    for err in exc.errors():
        key = ".".join(str(part) for part in err["loc"]) or "(root)"
        lines.append(f"  - {key}: {err['msg']}")
    return "\n".join(lines)


def load_app_config(path: Path) -> AppConfig:
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"config.yaml is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml must be a mapping at the top level")
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(_format_validation(str(path), exc)) from exc


def load_secrets(env_path: Path | None) -> Secrets:
    env_file = env_path if env_path and env_path.exists() else None
    return Secrets(_env_file=env_file)


def load_settings(root: Path, config_path: Path | None = None) -> Settings:
    """FR-CFG-1: load config.yaml + .env and validate."""
    root = root.resolve()
    config = load_app_config(config_path or root / "config.yaml")
    secrets = load_secrets(root / ".env")
    return Settings(config=config, secrets=secrets, paths=Paths(root))


REQUIRED_SECRETS_P1 = ("gemini_api_key", "youtube_client_secret_path")  # plus one stock key: Pixabay or Pexels


def missing_secrets(secrets: Secrets, names: tuple[str, ...] = REQUIRED_SECRETS_P1) -> list[str]:
    return [name.upper() for name in names if not getattr(secrets, name)]
