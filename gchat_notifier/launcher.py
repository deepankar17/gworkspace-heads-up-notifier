"""Open Google Chat (the Chrome app window), Gmail, Calendar or Meet, and handle
gchat-notifier: links.

Any web page can try to launch a gchat-notifier: link, so the handler only ever opens
https://chat.google.com/..., or mail/calendar/meet.google.com/... in the work Chrome
profile, and passes the URL to Chrome as a single argument, never via a shell.
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import osutil
from .config import PROTOCOL

log = logging.getLogger(__name__)

CHAT_HOME = "https://chat.google.com/"
CALENDAR_HOME = "https://calendar.google.com/"
APP_ID_RE = re.compile(r"^[a-p]{32}$")  # Chrome extension/app id alphabet
PROFILE_RE = re.compile(r"^[\w .-]{1,64}$")


def _host_ok(url: str | None, host: str) -> bool:
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname == host
            and parts.port is None and "@" not in parts.netloc)  # no user-info at all, even empty


def chat_url_ok(url: str | None) -> bool:
    return _host_ok(url, "chat.google.com")


# Opened in the work Chrome profile (Chat links open the Chat app instead).
_PROFILE_HOSTS = ("mail.google.com", "calendar.google.com", "meet.google.com")


def profile_url_ok(url: str | None) -> bool:
    return any(_host_ok(url, host) for host in _PROFILE_HOSTS)


def profile_ok(profile: str) -> bool:
    """A Chrome profile folder name: no path parts, and not "." or ".." (outside Chrome's folder)."""
    return bool(PROFILE_RE.match(profile)) and profile.strip(". ") != ""


def chrome_target(cfg: dict) -> tuple[str, str, str] | None:
    """(Chrome's program, profile, app_id) of the Chat app's Chrome, validated once for every caller.
    app_id is "" when missing or malformed; None when Chrome or the profile is unusable."""
    pwa = cfg.get("chat_pwa") or {}
    chrome = pwa.get("chrome") or ""
    profile = pwa.get("profile") or "Default"
    if not chrome or not Path(chrome).exists() or not profile_ok(profile):
        return None
    app_id = pwa.get("app_id") or ""
    return chrome, profile, app_id if APP_ID_RE.match(app_id) else ""


def build_launch_uri(url: str) -> str:
    return f"{PROTOCOL}:open?u={quote(url, safe='')}"


def parse_launch_uri(uri: str | None) -> str | None:
    """gchat-notifier:open?u=<url> -> url, if it is a Chat, Gmail, Calendar or Meet link."""
    if not uri or not uri.lower().startswith(PROTOCOL + ":"):
        return None
    rest = uri[len(PROTOCOL) + 1:].lstrip("/")
    action, _, query = rest.partition("?")
    if action.rstrip("/").lower() != "open":
        return None
    url = (parse_qs(query).get("u") or [None])[0]
    return url if (chat_url_ok(url) or profile_url_ok(url)) else None


def _chrome_args(cfg: dict, url: str | None) -> list[str] | None:
    target = chrome_target(cfg)
    if target is None:
        return None
    chrome, profile, app_id = target
    if profile_url_ok(url):  # work profile, not whichever one the default browser picks
        return [chrome, f"--profile-directory={profile}", url]
    if not app_id:
        return None
    args = [chrome, f"--profile-directory={profile}", f"--app-id={app_id}"]
    if url:
        args.append(f"--app-launch-url-for-shortcuts-menu-item={url}")
    return args


def open_url(cfg: dict, url: str | None = None) -> None:
    """Open a Chat link in the Chrome Chat app, a Gmail/Calendar/Meet link in the same Chrome
    profile, or the Chat app's home when the link is missing or not trusted."""
    if not (chat_url_ok(url) or profile_url_ok(url)):
        url = None
    args = _chrome_args(cfg, url)
    if args:
        try:
            subprocess.Popen(args, close_fds=True, **osutil.POPEN_DETACHED)
            return
        except OSError as exc:
            log.warning("could not start Chrome: %s", exc)
    osutil.open_in_browser(url or CHAT_HOME)  # default browser as a fallback
