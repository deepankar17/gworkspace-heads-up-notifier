"""Paths, defaults and the user-editable config.json."""

from __future__ import annotations

import copy
import json
import logging
import os
import sys
from pathlib import Path

MAC = sys.platform == "darwin"  # the one platform check; osutil re-exports it
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

APP_NAME = "gchat-notifier"  # data folder name
DISPLAY_NAME = "GWorkspace Heads-Up Notifier"  # what people see: tray, alerts, Start menu, Installed apps
# The packaged app's file and folder name (exe, %LOCALAPPDATA%\Programs\<name>, build output). Kept without
# spaces and unchanged, so an update replaces the existing install. packaging/build.ps1 reads it.
FILE_NAME = "GWorkspaceHeadsUpNotifier"
EXE_NAME = f"{FILE_NAME}.exe"
# Windows keeps your notification choices per id: keep it unchanged from now on so they survive updates.
AUMID = "GWorkspace.HeadsUpNotifier"  # registered under HKCU\Software\Classes\AppUserModelId by --setup
PROTOCOL = "gchat-notifier"  # toast clicks come back as gchat-notifier:open?u=...

if MAC:
    APP_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
else:
    APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP_NAME
# Windows: where the installer puts the app (packaging/setup_main.py), so an update replaces it there.
INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / FILE_NAME
# Why the installer's last /quiet run failed (setup_main writes it, the app shows it once and removes it).
SETUP_ERROR_FILE = APP_DIR / "setup-error.txt"
# The tray's About… while Settings is open already: that window switches to its About tab and removes it.
SHOW_ABOUT_FILE = APP_DIR / "show-about"
CONFIG_FILE = APP_DIR / "config.json"
CLIENT_SECRET_FILE = APP_DIR / "client_secret.json"
# Windows: the token, DPAPI-encrypted (readable only by this Windows user). macOS: the token is in
# the login Keychain and this file only marks that you are signed in (see keychain.py).
TOKEN_FILE = APP_DIR / "token.bin"
ICON_FILE = APP_DIR / "icon.png"  # the app's bell: alert sender icon
APP_ICO_FILE = APP_DIR / "app.ico"  # the bell for shortcuts
CHAT_ICON_FILE = APP_DIR / "chat.png"  # optional: your own icon for Chat banners (else Chrome's Chat app icon)
# Google's own product icons, downloaded once by icons.fetch_google_icons(); drawn stand-ins if missing
GOOGLE_CHAT_ICON_FILE = APP_DIR / "google-chat.png"  # Chat banners when Chrome has no Chat app
MAIL_ICON_FILE = APP_DIR / "gmail.ico"
CALENDAR_ICON_FILE = APP_DIR / "calendar.png"
PARKED_FILE = APP_DIR / "parked.json"  # banners you parked to act on later (title, preview, link)
LOG_FILE = APP_DIR / "gchat-notifier.log"  # the tray process only: it alone rotates this file
CLI_LOG_FILE = APP_DIR / "gchat-notifier-cli.log"  # every run except the tray (alert clicks, --link-client…)

# Kinds of alert that each have their own banner settings.
KIND_LABELS = {"chat_dm": "Chat: direct messages", "chat": "Chat: spaces and group chats",
               "mail": "Email", "calendar": "Calendar"}
KINDS = tuple(KIND_LABELS)
BANNER_SECONDS_MAX = 3600
# The per-kind settings and what each kind's value must be: bool, or a whole number up to this.
PER_KIND = {"banner_seconds": BANNER_SECONDS_MAX, "show_text": bool, "show_while_presenting": bool}

DEFAULTS: dict = {
    # How often to ask Google for new activity. One call per poll plus one per active space.
    "poll_seconds": 15,
    # Re-check read state (to lower the unread count) every N polls.
    "readstate_every_polls": 4,
    # On start, look this far back for unread spaces to seed the count.
    "seed_unread_days": 3,
    "seed_unread_max_spaces": 30,
    # "mentions": alert only when you are @mentioned (plus the two switches below); "all": every message.
    "alert_on": "mentions",
    "mentions_include_direct_messages": True,
    "mentions_include_all": True,  # @all in a space
    # Email: alert for new unread Inbox mail with you in the To line (CC too if enabled).
    "email_alerts": True,
    "email_include_cc": False,
    # Empty = the Gmail window of the signed-in address ("Inbox - you@example.com - ... Mail").
    "gmail_window_title_regex": "",
    # Calendar (primary calendar): meeting reminders N minutes before (every timed meeting,
    # declined ones too) and one banner when a new invite arrives.
    "calendar_alerts": True,
    "calendar_reminder_minutes": [10, 1],
    "calendar_invites": True,
    "calendar_refresh_seconds": 60,  # ask Google about meetings and new invites at most this often
    # Follow each space's own Chat setting (muted, "@mentions only", "main conversations").
    "respect_space_settings": True,
    # "top-right": macOS-style banner in the top-right corner (also kept silently in the
    # Windows notification centre); "windows": the normal Windows pop-up at the bottom right.
    "popup_position": "top-right",
    # Per kind of alert (see KINDS):
    # seconds a banner stays: 0 = until you click it or press the cross; >0 = it closes itself
    "banner_seconds": {kind: 0 for kind in KINDS},
    # message text (email subject and preview, meeting name); off on shared screens
    "show_text": {kind: True for kind in KINDS},
    # banners while you present, share your screen or run a full-screen app
    "show_while_presenting": {kind: False for kind in KINDS},
    "sound": True,
    # A banner left alone (one that stays until you act) shakes once and turns orange every N
    # minutes, until you click, close, snooze or park it. 0: never.
    "nudge_minutes": 5,
    # Ask GitHub once a day whether a newer version is out (a banner offers it; nothing installs by itself).
    "check_for_updates": True,
    # Alerts from bots (Jira, Jenkins...) too.
    "notify_bots": True,
    # No alert while the Chat window is the active window; it still counts as unread.
    "skip_when_chat_focused": True,
    "chat_window_title_regex": r"(^|\s)Google Chat($|\s)|^(\(\d+\)\s*)?Chat(\s[-\u2013|].*)?$",
    # Filled in by --setup from the Chrome "Google Chat" app shortcut.
    "chat_pwa": {
        "chrome": MAC_CHROME if MAC else r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "profile": "Default",
        "app_id": "",
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def write_atomic(path: Path, data: bytes) -> None:
    """Write a whole file or nothing: a reader (the tray app) never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def read_user(strict: bool = False) -> dict:
    """What config.json holds (not merged with the defaults). Missing: {}. Unreadable: {},
    or ValueError/OSError when strict."""
    try:
        user = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig") or "{}")  # Notepad/PS 5.1 add a BOM
        if not isinstance(user, dict):
            raise ValueError("config.json must hold an object { ... }")
        return user
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if strict:
            raise
        logging.getLogger(__name__).warning("config.json unreadable, using defaults: %s", exc)
        return {}


def save_user(cfg: dict) -> None:
    write_atomic(CONFIG_FILE, json.dumps(cfg, indent=2, ensure_ascii=False).encode("utf-8"))


def _migrate(user: dict) -> dict:
    """Settings that became per kind: an old single value applies to every kind."""
    for old, new in (("popup_seconds", "banner_seconds"), ("show_message_preview", "show_text")):
        if old in user:
            value = user.pop(old)
            user.setdefault(new, {kind: value for kind in KINDS})
    return user


def load() -> dict:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    cfg = _validate(_merge(DEFAULTS, _migrate(read_user())))
    if MAC:  # no notification-centre style on macOS: always the banners
        cfg["popup_position"] = "top-right"
    return cfg


_CHOICES = {"alert_on": ("mentions", "all"), "popup_position": ("top-right", "windows")}
MINIMUM = {"nudge_minutes": 0, "poll_seconds": 5, "readstate_every_polls": 1, "seed_unread_days": 0,
           "seed_unread_max_spaces": 0, "calendar_refresh_seconds": 15}


def _validate(cfg: dict) -> dict:
    """A typo in config.json falls back to the default (and is logged) instead of stopping
    the app or silently changing behaviour."""
    warn = logging.getLogger(__name__).warning
    for key, low in MINIMUM.items():
        try:
            cfg[key] = max(low, int(cfg[key]))
        except (TypeError, ValueError):
            warn("config.json: %s=%r is not a number, using %r", key, cfg[key], DEFAULTS[key])
            cfg[key] = DEFAULTS[key]
    for key, allowed in _CHOICES.items():
        if cfg[key] not in allowed:
            warn("config.json: %s=%r is not one of %s, using %r", key, cfg[key], allowed, DEFAULTS[key])
            cfg[key] = DEFAULTS[key]
    for key, default in DEFAULTS.items():
        if isinstance(default, bool) and not isinstance(cfg[key], bool):
            warn("config.json: %s should be true or false, using %r", key, default)
            cfg[key] = default
    for key, rule in PER_KIND.items():  # one valid value per kind
        values = cfg[key] if isinstance(cfg[key], dict) else {}
        if not isinstance(cfg[key], dict):
            warn("config.json: %s should list a value per kind (%s), using the defaults", key, ", ".join(KINDS))
        checked = {}
        for kind in KINDS:
            value = values.get(kind, DEFAULTS[key][kind])
            ok = (isinstance(value, bool) if rule is bool
                  else isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= rule)
            if not ok:
                warn("config.json: %s.%s=%r is not valid, using %r", key, kind, value, DEFAULTS[key][kind])
                value = DEFAULTS[key][kind]
            checked[kind] = value
        cfg[key] = checked
    raw = cfg["calendar_reminder_minutes"]
    try:
        if isinstance(raw, (str, bytes)):  # "10" would otherwise be read digit by digit
            raise TypeError("not a list")
        minutes = sorted({m for m in map(int, raw) if 0 < m <= 24 * 60}, reverse=True)
    except (TypeError, ValueError):
        minutes = []
    if not minutes:
        warn("config.json: calendar_reminder_minutes=%r is not a list of minutes, using %r",
             cfg["calendar_reminder_minutes"], DEFAULTS["calendar_reminder_minutes"])
        minutes = list(DEFAULTS["calendar_reminder_minutes"])
    cfg["calendar_reminder_minutes"] = minutes
    return cfg


def setup_logging(verbose: bool = False, log_file: Path = LOG_FILE) -> None:
    """Windows cannot rename a log another process has open, so each kind of process
    rotates its own file (see LOG_FILE / CLI_LOG_FILE)."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler

    handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    # Never log request URLs/headers at DEBUG from these libraries (they can carry tokens).
    # google_auth_oauthlib.flow logs the OAuth redirect line, which carries the one-time code.
    for noisy in ("urllib3", "google.auth", "google_auth_oauthlib", "requests_oauthlib", "oauthlib", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
