"""The OAuth client file people download from their own Google Cloud project: check it and put it
in place. Used by the Settings window and by `--link-client` (kept free of the Tk window so the
command stays light)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from . import config
from .config import CLIENT_SECRET_FILE, TOKEN_FILE

log = logging.getLogger(__name__)

_CLIENT_KEYS = ("client_id", "client_secret", "auth_uri", "token_uri")


def check_client_file(data: bytes) -> str | None:
    """None if this is a usable Desktop-app OAuth client file, else what is wrong with it."""
    try:
        info = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return "This is not an OAuth client file (it is not valid JSON)."
    if not isinstance(info, dict):
        return "This is not an OAuth client file."
    if "web" in info:
        return "This is a Web application client. Create a Desktop app client instead."
    client = info.get("installed")
    if not isinstance(client, dict) or not all(isinstance(client.get(k), str) and client[k] for k in _CLIENT_KEYS):
        return "This is not a Desktop app OAuth client file (Google Cloud → Clients → Download JSON)."
    if not client["client_id"].endswith(".apps.googleusercontent.com"):
        return "The client id in this file does not look like a Google OAuth client id."
    # A crafted file could send the sign-in or its one-time code somewhere else: Google's only.
    if not (client["auth_uri"].startswith("https://accounts.google.com/")
            and client["token_uri"].startswith(("https://oauth2.googleapis.com/", "https://accounts.google.com/"))):
        return "This file sends sign-in to an address that is not Google's. Download it again from Google Cloud."
    return None


def link_client_file(source: str | Path, target: Path | None = None) -> bool:
    """Check the chosen file and copy it into place. Raises ValueError if it is unusable.
    Returns True when this removed the previous sign-in.

    A token only works with the client that issued it, so linking a different client also
    forgets the stored sign-in: the tray then asks for a new one instead of calling Google
    with a token from the old (often deleted) project. Re-linking the same client keeps it
    (an unreadable old file counts as a different client: one extra sign-in is the safe side)."""
    target = target or CLIENT_SECRET_FILE
    token = target.with_name(TOKEN_FILE.name)  # they share the app folder (and a test's temp one)
    data = Path(source).read_bytes()
    problem = check_client_file(data)
    if problem:
        raise ValueError(problem)
    old_id = linked_client_id(target)
    config.write_atomic(target, data)
    log.info("OAuth client file linked")
    if old_id != _client_id(data) and token.exists():
        try:  # the link itself is done: a stuck token must not report it as failed
            token.unlink()
            # No revoke: that is a network call, and the old project is usually gone already.
            # macOS: token.bin is only the marker; the running tray sees it go and its sign-out
            # clears the Keychain item, and the next sign-in overwrites it in any case.
            log.info("different client linked: the old sign-in was removed here (not revoked at "
                     "Google), sign in again")
            return True
        except OSError as exc:
            log.warning("different client linked, but the old sign-in could not be removed (%s): "
                        "sign out and in again in Settings", exc.__class__.__name__)
    return False


def _client_id(data: bytes) -> str | None:
    try:
        return json.loads(data.decode("utf-8-sig"))["installed"]["client_id"]
    except (ValueError, KeyError, TypeError):  # UnicodeDecodeError is a ValueError
        return None


def linked_client_id(path: Path | None = None) -> str | None:
    try:
        return _client_id((path or CLIENT_SECRET_FILE).read_bytes())
    except OSError:
        return None
