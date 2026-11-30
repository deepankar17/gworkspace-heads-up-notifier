"""macOS set-up: what the Windows setup program does, done by the app itself (a Mac app is
just dragged to Applications, so nothing else runs it).

* finds the Chrome "Google Chat" app, so alerts open in it (config.json ``chat_pwa``);
* starts the app when you log in: a LaunchAgent in ~/Library/LaunchAgents (turn it off in
  System Settings → General → Login Items, or with ``--setup --no-startup``).

first_start() does this once, the first time the app runs (again if the app was moved);
``--setup`` does it on request and ``--uninstall`` undoes it. The ``gchat-notifier:`` link is
declared in the app's Info.plist (packaging/build_mac.sh), so macOS registers it by itself.
"""

from __future__ import annotations

import json
import logging
import os
import plistlib
import shutil
import signal
import subprocess
from pathlib import Path

from . import config, launcher, macutil
from .config import APP_DIR, AUMID, DISPLAY_NAME

log = logging.getLogger(__name__)

LABEL = AUMID  # the LaunchAgent's name, "GWorkspace.HeadsUpNotifier"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
SETUP_MARK = APP_DIR / "mac-setup.json"  # first start done; {"startup": bool}
CHROME = "Contents/MacOS/Google Chrome"
CHROME_APPS = (Path("/Applications/Google Chrome.app"), Path.home() / "Applications" / "Google Chrome.app")
SHIM_FOLDERS = (Path.home() / "Applications" / "Chrome Apps.localized", Path.home() / "Applications" / "Chrome Apps")
LAUNCHCTL = "/bin/launchctl"


# ------------------------------------------------------------------ pieces (pure, tested)

def agent_plist(command: list[str]) -> dict:
    """The LaunchAgent: start the app once at login, in your desktop session."""
    return {"Label": LABEL, "ProgramArguments": list(command), "RunAtLoad": True,
            "LimitLoadToSessionType": "Aqua", "ProcessType": "Interactive",
            "WorkingDirectory": str(APP_DIR)}


def parse_chat_app(info: dict, chrome: str) -> dict | None:
    """chat_pwa settings from the Info.plist of Chrome's "Google Chat" app, or None.
    Chrome writes the app id and the profile folder into the app it creates for you."""
    app_id = str(info.get("CrAppModeShortcutID") or "")
    profile = Path(str(info.get("CrAppModeProfileDir") or "Default")).name  # a folder name or path
    if not launcher.PROFILE_RE.match(profile) or profile.strip(". ") == "":
        return None
    return {"chrome": chrome, "profile": profile, "app_id": app_id if launcher.APP_ID_RE.match(app_id) else ""}


# ------------------------------------------------------------------ side effects

def find_chrome() -> str | None:
    for app in CHROME_APPS:
        if (app / CHROME).exists():
            return str(app / CHROME)
    return None


def find_chat_app(chrome: str) -> dict | None:
    """The first Chrome "Google Chat" app found, as chat_pwa settings."""
    for folder in SHIM_FOLDERS:
        for shim in sorted(folder.glob("Google Chat*.app")) if folder.is_dir() else []:
            try:
                with open(shim / "Contents" / "Info.plist", "rb") as handle:
                    pwa = parse_chat_app(plistlib.load(handle), chrome)
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
            if pwa:
                return pwa
    return None


def _write_agent(command: list[str]) -> None:
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    config.write_atomic(AGENT, plistlib.dumps(agent_plist(command)))


def setup(startup: bool = True) -> list[str]:
    """Set up this copy of the app. Returns what was done, for the caller to report."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    chrome = find_chrome()
    pwa = find_chat_app(chrome) if chrome else None
    if pwa:
        user = config.read_user()
        user["chat_pwa"] = pwa
        config.save_user(user)
    if startup:
        _write_agent(macutil.self_command())
    else:
        AGENT.unlink(missing_ok=True)
    config.write_atomic(SETUP_MARK, json.dumps({"startup": startup}).encode("utf-8"))
    done = [f"Chrome Google Chat app found (profile {pwa['profile']})" if pwa
            else "Chrome Google Chat app not found: alerts open Chat in your browser",
            "starts when you log in" if startup else "does not start at login"]
    log.info("setup: %s", "; ".join(done))
    return done


def first_start() -> bool:
    """On the first start, set up as an installer would (True: config.json may have changed);
    later, follow the app if it was moved. Never fails the start."""
    try:
        if not SETUP_MARK.exists():
            setup(startup=True)
            return True
        if AGENT.exists():  # still wanted: point it at where the app is now
            with open(AGENT, "rb") as handle:
                current = plistlib.load(handle).get("ProgramArguments")
            if current != macutil.self_command():
                _write_agent(macutil.self_command())
                log.info("login item updated: the app moved")
    except Exception:
        log.exception("first-start set-up failed")
    return False


def _running_tray_pid() -> int | None:
    """The tray app's pid, if one is running (its lock is held)."""
    import fcntl

    path = macutil.lock_path("Local\\gchat-notifier-tray")
    try:
        with open(path, "r+", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:  # held: it runs, and the file holds its pid
                pid = int(handle.read().strip() or 0)
                return pid if pid and pid != os.getpid() else None
            return None  # nobody holds it: an old file
    except (OSError, ValueError):
        return None


def uninstall(purge: bool = False) -> None:
    """Undo setup(), stop the running app; with purge also settings, sign-in and the Keychain item."""
    subprocess.run([LAUNCHCTL, "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    AGENT.unlink(missing_ok=True)
    pid = _running_tray_pid()
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if purge:
        from . import keychain
        try:
            keychain.forget()
        except OSError as exc:
            log.warning("Keychain item not removed: %s", exc)
        shutil.rmtree(APP_DIR, ignore_errors=True)
    log.info("uninstalled%s", " (settings and sign-in removed)" if purge else "")


def run_uninstall(quiet: bool = False, purge: bool = False) -> int:
    """quiet: no questions (keeps settings unless purge)."""
    ask = macutil.message_box
    if not quiet and ask(f"Remove {DISPLAY_NAME} from this Mac?", DISPLAY_NAME, macutil.MB_QUESTION) != macutil.IDYES:
        return 1
    purge = purge or (not quiet and ask(
        "Also delete your settings, your Google sign-in in the Keychain and the linked client file?\n\n"
        "Choose No to keep them for a later re-install.", DISPLAY_NAME, macutil.MB_QUESTION) == macutil.IDYES)
    uninstall(purge)
    bundle = macutil.install_dir()
    if not quiet:
        ask(f"{DISPLAY_NAME} no longer starts at login." + (
            f"\n\nTo finish, drag {bundle.name} from {bundle.parent} to the Trash." if bundle else ""), DISPLAY_NAME)
    return 0
