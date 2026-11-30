"""Sign in through the user's own Chrome profile and keep the token encrypted on disk.

The sign-in page opens in the same Chrome profile as the Google Chat app, so JumpCloud
sees the managed browser it already trusts. This process only receives the OAuth code
on a localhost redirect; it never shows a Google page itself.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import webbrowser

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

if sys.platform == "darwin":
    from . import keychain as vault  # the login Keychain; token.bin only marks "signed in"
else:
    from . import dpapi as vault  # token.bin holds the token, encrypted for this Windows user
from .config import CLIENT_SECRET_FILE, DISPLAY_NAME, TOKEN_FILE, write_atomic
from .launcher import chrome_target

log = logging.getLogger(__name__)

# Read-only except chat.users.spacesettings, which has no read-only variant; the app only GETs it.
SCOPES = [
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/chat.messages.readonly",
    "https://www.googleapis.com/auth/chat.users.readstate.readonly",
    "https://www.googleapis.com/auth/chat.users.spacesettings",
    "https://www.googleapis.com/auth/directory.readonly",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.readonly",  # email alerts (sender, subject, first line)
    "https://www.googleapis.com/auth/calendar.events.readonly",  # meeting reminders + new invites
]
# Without these two the app cannot work at all; the rest degrade gracefully.
REQUIRED_SCOPES = {SCOPES[0], SCOPES[1]}

# Google's consent screen lets people untick scopes; accept a partial grant instead of failing.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class SignInError(Exception):
    def __init__(self, message: str, reason: str = "failed"):
        super().__init__(message)
        self.reason = reason  # "no_client_file" | "not_completed" | "not_granted" | "not_saved"


def load_credentials() -> Credentials | None:
    if not TOKEN_FILE.exists():
        return None
    try:
        info = json.loads(vault.unprotect(TOKEN_FILE.read_bytes()).decode("utf-8"))
        creds = Credentials.from_authorized_user_info(info)
    except Exception as exc:  # corrupt file, other Windows user, old format
        log.warning("stored token unusable, sign-in needed: %s", exc.__class__.__name__)
        return None
    if not REQUIRED_SCOPES <= set(creds.scopes or []):
        log.warning("stored token lacks Chat scopes, sign-in needed")
        return None
    return creds


def save_credentials(creds: Credentials) -> None:
    write_atomic(TOKEN_FILE, vault.protect(creds.to_json().encode("utf-8")))


REVOKE = "https://oauth2.googleapis.com/revoke"


def sign_out(revoke: bool = True) -> None:
    """Forget the token here and, best effort, tell Google to revoke it too."""
    creds = load_credentials() if revoke else None
    TOKEN_FILE.unlink(missing_ok=True)
    try:
        vault.forget()
    except OSError as exc:
        log.warning("stored token not removed: %s", exc)
    token = creds and (creds.refresh_token or creds.token)
    if token:
        import requests
        try:
            requests.post(REVOKE, data={"token": token}, timeout=10)
        except requests.RequestException as exc:
            log.info("token revoke at Google failed (%s); it stays valid until revoked in the account",
                     exc.__class__.__name__)


def _chrome_browser(cfg: dict) -> str | None:
    """Register the Chat app's Chrome profile as a webbrowser target and return its name."""
    target = chrome_target(cfg)
    if target is None:
        return None
    chrome, profile, _ = target
    webbrowser.register(
        "gchat-notifier-chrome", None,
        webbrowser.BackgroundBrowser([chrome, f"--profile-directory={profile}", "%s"]),
    )
    return "gchat-notifier-chrome"


def sign_in(cfg: dict) -> Credentials:
    if not CLIENT_SECRET_FILE.exists():
        raise SignInError(f"OAuth client file missing: {CLIENT_SECRET_FILE}", "no_client_file")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), SCOPES)
    try:
        creds = flow.run_local_server(
            host="localhost",
            port=0,
            open_browser=True,
            browser=_chrome_browser(cfg),
            authorization_prompt_message="",
            success_message=f"Signed in to {DISPLAY_NAME}. You can close this tab.",
            timeout_seconds=300,
            access_type="offline",
            prompt="consent",
        )
    except Exception as exc:
        # Timeout leaves the local server without a request and surfaces as an AttributeError.
        raise SignInError(f"sign-in not completed ({exc.__class__.__name__})", "not_completed") from exc
    if not REQUIRED_SCOPES <= set(creds.scopes or []):
        raise SignInError("Chat access was not granted on the consent screen", "not_granted")
    try:
        save_credentials(creds)
    except OSError as exc:  # e.g. the Keychain refused it
        raise SignInError(f"sign-in could not be saved: {exc}", "not_saved") from exc
    log.info("signed in; scopes granted: %d of %d", len(set(creds.scopes or []) & set(SCOPES)), len(SCOPES))
    return creds
