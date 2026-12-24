"""Which part of a web address names the site."""

from __future__ import annotations

_HOSTING_SUFFIXES = {
    *("github.io", "vercel.app", "netlify.app", "pages.dev", "workers.dev", "herokuapp.com", "web.app"),
    *("streamlit.app", "hf.space", "onrender.com", "fly.dev", "lovable.app", "replit.app"),
}
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov"}


def site_of(domain: str) -> str:
    """docs.kyde.com -> kyde.com, app.example.co.uk -> example.co.uk, cool.github.io -> cool.github.io."""
    parts = [p for p in domain.lower().split(".") if p and p != "www"]
    if len(parts) >= 3 and (".".join(parts[-2:]) in _HOSTING_SUFFIXES or parts[-2] in _SECOND_LEVEL):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def site_label(domain: str) -> str:
    """The brand part of a domain: kyde.com -> kyde, app.example.co.uk -> example, cool.github.io -> cool."""
    return site_of(domain).split(".")[0]
