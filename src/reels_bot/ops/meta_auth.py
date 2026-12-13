"""One-time Meta sign-in and automatic token refresh (FR-PUB-IG-1, FR-PUB-FB-1, FR-TOK-2)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlparse

from reels_bot.http import HttpClient
from reels_bot.interfaces import Alerter, PublishError
from reels_bot.ops.log import log_event
from reels_bot.ops.tokens import TokenStore, days_left, expires_at_from
from reels_bot.publish import facebook, instagram
from reels_bot.publish.meta import FB_GRAPH, GRAPH_VERSION, meta_call

REFRESH_WHEN_DAYS_LEFT = 30
ALERT_DAYS_LEFT = 7
DEFAULT_REDIRECT = "https://localhost/"


def code_from_redirect(pasted: str) -> str:
    """Accept either the full redirected URL or just the code."""
    pasted = pasted.strip()
    if pasted.startswith("http"):
        codes = parse_qs(urlparse(pasted).query).get("code", [""])
        pasted = codes[0]
    return pasted.removesuffix("#_")


def instagram_authorize_url(app_id: str, redirect_uri: str) -> str:
    query = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": ",".join(instagram.SCOPES),
    }
    return "https://www.instagram.com/oauth/authorize?" + urlencode(query)


def auth_instagram(
    http: HttpClient,
    store: TokenStore,
    app_id: str,
    app_secret: str,
    redirect_uri: str,
    ask: Callable[[str], str],
) -> None:
    pasted = ask(
        "Open this URL, approve, then paste the full URL you were sent to:\n"
        + instagram_authorize_url(app_id, redirect_uri)
    )
    code = code_from_redirect(pasted)
    short = meta_call(
        http,
        "instagram",
        "oauth.access_token",
        "POST",
        "https://api.instagram.com/oauth/access_token",
        data={
            "client_id": app_id,
            "client_secret": app_secret,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code,
        },
    )
    long_lived = meta_call(
        http,
        "instagram",
        "ig_exchange_token",
        "GET",
        "https://graph.instagram.com/access_token",
        params={
            "grant_type": "ig_exchange_token",
            "client_secret": app_secret,
            "access_token": short["access_token"],
        },
    )
    store.save(
        instagram.TOKEN_NAME,
        {
            "access_token": long_lived["access_token"],
            "user_id": str(short.get("user_id", "")),
            "expires_at": expires_at_from(long_lived.get("expires_in")),
            "refreshed_at": datetime.now(UTC).isoformat(),
        },
    )


def facebook_authorize_url(app_id: str, redirect_uri: str) -> str:
    query = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": ",".join(facebook.SCOPES),
    }
    return f"https://www.facebook.com/{GRAPH_VERSION}/dialog/oauth?" + urlencode(query)


def auth_facebook(
    http: HttpClient,
    store: TokenStore,
    app_id: str,
    app_secret: str,
    redirect_uri: str,
    page_id: str,
    ask: Callable[[str], str],
) -> None:
    pasted = ask(
        "Open this URL, approve, then paste the full URL you were sent to:\n"
        + facebook_authorize_url(app_id, redirect_uri)
    )
    code = code_from_redirect(pasted)
    short = meta_call(
        http,
        "facebook",
        "oauth.access_token",
        "GET",
        f"{FB_GRAPH}/oauth/access_token",
        params={"client_id": app_id, "client_secret": app_secret, "redirect_uri": redirect_uri, "code": code},
    )
    long_lived = meta_call(
        http,
        "facebook",
        "fb_exchange_token",
        "GET",
        f"{FB_GRAPH}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short["access_token"],
        },
    )
    page = meta_call(
        http,
        "facebook",
        "page.access_token",
        "GET",
        f"{FB_GRAPH}/{page_id}",
        params={"fields": "access_token,name", "access_token": long_lived["access_token"]},
    )
    if not page.get("access_token"):
        raise PublishError("Could not get a Page access token; check your role on the Page", kind="account")
    debug = meta_call(
        http,
        "facebook",
        "debug_token",
        "GET",
        f"{FB_GRAPH}/debug_token",
        params={"input_token": page["access_token"], "access_token": f"{app_id}|{app_secret}"},
    )
    expires = int((debug.get("data") or {}).get("expires_at", 0) or 0)
    store.save(
        facebook.TOKEN_NAME,
        {
            "page_token": page["access_token"],
            "page_id": page_id,
            "page_name": page.get("name", ""),
            "expires_at": datetime.fromtimestamp(expires, UTC).isoformat() if expires else None,
        },
    )


def refresh_meta_tokens(
    http: HttpClient, store: TokenStore, alerter: Alerter | None, now: datetime | None = None
) -> list[str]:
    """FR-TOK-2: refresh long-lived tokens before they expire; alert 7 days before expiry if refresh fails."""
    now = now or datetime.now(UTC)
    notes: list[str] = []
    ig = store.load(instagram.TOKEN_NAME)
    if ig and ig.get("access_token"):
        left = days_left(ig.get("expires_at"), now)
        refreshed_at = ig.get("refreshed_at")
        old_enough = not refreshed_at or (now - datetime.fromisoformat(refreshed_at)).total_seconds() > 86400
        if left is not None and left < REFRESH_WHEN_DAYS_LEFT and old_enough:
            try:
                data = meta_call(
                    http,
                    "instagram",
                    "refresh_access_token",
                    "GET",
                    "https://graph.instagram.com/refresh_access_token",
                    params={"grant_type": "ig_refresh_token", "access_token": ig["access_token"]},
                )
                store.save(
                    instagram.TOKEN_NAME,
                    {
                        **ig,
                        "access_token": data["access_token"],
                        "expires_at": expires_at_from(data.get("expires_in"), now),
                        "refreshed_at": now.isoformat(),
                    },
                )
                notes.append("instagram token refreshed")
                left = days_left(expires_at_from(data.get("expires_in"), now), now)
            except PublishError as exc:
                log_event("token_refresh_failed", platform="instagram", kind=exc.kind)
        if left is not None and left <= ALERT_DAYS_LEFT:
            _alert(alerter, f"Instagram token expires in {left:.0f} days. Run `reels-bot auth instagram`.")
            notes.append("instagram expiry alert")
    fb = store.load(facebook.TOKEN_NAME)
    if fb and fb.get("expires_at"):
        left = days_left(fb.get("expires_at"), now)
        if left is not None and left <= ALERT_DAYS_LEFT:
            _alert(alerter, f"Facebook Page token expires in {left:.0f} days. Run `reels-bot auth facebook`.")
            notes.append("facebook expiry alert")
    return notes


def _alert(alerter: Alerter | None, text: str) -> None:
    log_event("token_expiry_warning", message=text)
    if alerter is not None:
        alerter.send(text)
