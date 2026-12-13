"""One-way alerts through Telegram or Gmail SMTP (FR-ALERT-1, FR-ALERT-2). Alerts never wait for a reply."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from reels_bot.config import Secrets
from reels_bot.http import HttpClient
from reels_bot.ops.log import log_event

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
MAX_TELEGRAM_CHARS = 4000


class NullAlerter:
    def send(self, text: str) -> None:
        log_event("alert", channel="none", text=text[:500])


class TelegramAlerter:
    def __init__(self, http: HttpClient, bot_token: str, chat_id: str) -> None:
        self.http = http
        self.bot_token = bot_token
        self.chat_id = chat_id

    def send(self, text: str) -> None:
        try:
            self.http.request(
                "telegram",
                "sendMessage",
                "POST",
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={
                    "chat_id": self.chat_id,
                    "text": text[:MAX_TELEGRAM_CHARS],
                    "disable_web_page_preview": True,
                },
            )
        except Exception as exc:  # an alert failure must never stop the pipeline
            log_event("alert_failed", channel="telegram", error=type(exc).__name__)


class EmailAlerter:
    def __init__(self, user: str, app_password: str, to: str) -> None:
        self.user = user
        self.app_password = app_password
        self.to = to or user

    def send(self, text: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = "reels-bot: " + text.splitlines()[0][:80]
        msg["From"] = self.user
        msg["To"] = self.to
        msg.set_content(text)
        try:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
                smtp.login(self.user, self.app_password)
                smtp.send_message(msg)
        except Exception as exc:
            log_event("alert_failed", channel="email", error=type(exc).__name__)


def make_alerter(
    channel: str, secrets: Secrets, http: HttpClient
) -> NullAlerter | TelegramAlerter | EmailAlerter:
    if channel == "telegram" and secrets.telegram_bot_token and secrets.telegram_chat_id:
        return TelegramAlerter(http, secrets.telegram_bot_token, secrets.telegram_chat_id)
    if channel == "email" and secrets.smtp_user and secrets.smtp_app_password:
        return EmailAlerter(secrets.smtp_user, secrets.smtp_app_password, secrets.alert_email_to)
    return NullAlerter()
