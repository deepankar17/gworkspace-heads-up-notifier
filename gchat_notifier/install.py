"""Per-user install and uninstall, no admin rights: what the setup program and install.ps1 run.

``--setup`` (after the files are in place):
  * finds the Chrome "Google Chat" app, so alerts open in it (config.json ``chat_pwa``);
  * saves the alert icon and registers the alert sender name (Windows toasts need it);
  * registers the ``gchat-notifier:`` link that alert clicks use;
  * adds Start menu and (unless ``--no-startup``) Startup shortcuts;
  * for the packaged app, an entry under Settings → Apps → Installed apps.
``--uninstall`` undoes all of that; the packaged app's folder goes too, and, if you say so,
your settings and sign-in.

Everything lives under HKEY_CURRENT_USER and your own profile folders.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import winreg
from pathlib import Path

from . import __version__, config, launcher, winutil
from .config import APP_DIR, APP_ICO_FILE, AUMID, DISPLAY_NAME, EXE_NAME, ICON_FILE, PROTOCOL

log = logging.getLogger(__name__)

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\GChatNotifier"
AUMID_PARENT = r"Software\Classes\AppUserModelId"
AUMID_KEY = rf"{AUMID_PARENT}\{AUMID}"
NOTIFICATION_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings"  # per alert id
PROTOCOL_KEY = rf"Software\Classes\{PROTOCOL}"
START_MENU = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"
OLD_DISPLAY_NAMES = ("Google Chat Notifier", "GWorkspaceHeadsUpNotifier")  # earlier names: setup and uninstall remove their shortcuts


def _lnks(name: str) -> tuple[Path, Path]:
    """(Start menu, Startup) shortcut paths for an app name."""
    return START_MENU / f"{name}.lnk", START_MENU / "Startup" / f"{name}.lnk"


MENU_LNK, STARTUP_LNK = _lnks(DISPLAY_NAME)
CHAT_SHORTCUT = START_MENU / "Chrome Apps/Google Chat.lnk"
ALL_LNKS = [MENU_LNK, STARTUP_LNK] + [lnk for name in OLD_DISPLAY_NAMES for lnk in _lnks(name)]

# One PowerShell run reads the Chrome Chat app shortcut and writes ours (values arrive in
# environment variables, never inside the script text). Ours show the app's bell (app.ico).
_SHORTCUTS_PS = r"""
$sh = New-Object -ComObject WScript.Shell
$chat = @{t = ''; a = ''}
if (Test-Path -LiteralPath $env:GCN_CHAT) {
    $c = $sh.CreateShortcut($env:GCN_CHAT)
    $chat = @{t = $c.TargetPath; a = $c.Arguments}
}
foreach ($lnk in ($env:GCN_LINKS -split '\|')) {
    $s = $sh.CreateShortcut($lnk)
    $s.TargetPath = $env:GCN_TARGET; $s.Arguments = $env:GCN_ARGS; $s.WorkingDirectory = $env:GCN_DIR
    $s.Description = 'Alerts for Google Chat, Gmail and Calendar'
    $s.IconLocation = $env:GCN_ICON + ',0'
    $s.Save()
}
$chat | ConvertTo-Json -Compress
"""


# ------------------------------------------------------------------ pieces (pure, tested)

def parse_chat_shortcut(target: str, arguments: str) -> dict | None:
    """chat_pwa settings from the Chrome "Google Chat" app shortcut, or None if it is not one."""
    if not target.lower().endswith(("chrome.exe", "chrome_proxy.exe")):
        return None
    profile = re.search(r'--profile-directory=("[^"]+"|\S+)', arguments)
    app_id = re.search(r"--app-id=(\S+)", arguments)
    pwa = {"chrome": str(Path(target).with_name("chrome.exe")),
           "profile": profile.group(1).strip('"') if profile else "Default",
           "app_id": app_id.group(1) if app_id else ""}
    if not launcher.PROFILE_RE.match(pwa["profile"]):
        return None
    if not launcher.APP_ID_RE.match(pwa["app_id"]):
        pwa["app_id"] = ""  # the profile still opens Gmail / Calendar; Chat opens in the browser
    return pwa


def registry_entries(command: list[str]) -> list[tuple[str, str, object]]:
    """(key under HKCU, value name, value) to write: alert sender, link handler, Installed apps."""
    line = subprocess.list2cmdline
    entries: list[tuple[str, str, object]] = [
        (AUMID_KEY, "DisplayName", DISPLAY_NAME),
        (AUMID_KEY, "IconUri", str(ICON_FILE)),
        (PROTOCOL_KEY, "", f"URL:{DISPLAY_NAME}"),
        (PROTOCOL_KEY, "URL Protocol", ""),
        # %1 is the clicked link; the app only ever opens Google Chat / Gmail / Calendar / Meet.
        (PROTOCOL_KEY + r"\shell\open\command", "", line([*command, "--open"]) + ' "%1"'),
    ]
    folder = winutil.install_dir()
    if folder is not None:  # the packaged app; a source checkout is not an installed app
        entries += [(UNINSTALL_KEY, name, value) for name, value in (
            ("DisplayName", DISPLAY_NAME), ("DisplayVersion", __version__), ("Publisher", DISPLAY_NAME),
            ("DisplayIcon", command[0]), ("InstallLocation", str(folder)),
            ("UninstallString", line([*command, "--uninstall"])),
            ("QuietUninstallString", line([*command, "--uninstall", "--quiet"])),
            ("NoModify", 1), ("NoRepair", 1))]
    return entries


def stale_app_ids(registered: dict[str, str], current: str = AUMID, icon: Path = ICON_FILE) -> list[str]:
    """Alert sender ids an earlier version registered before the id was renamed: the same icon
    file (it lives in this app's own folder, so no other app uses it) under another id.
    registered: {alert id: its IconUri}."""
    return [app_id for app_id, uri in registered.items()
            if app_id != current and os.path.normcase(uri) == os.path.normcase(str(icon))]


def only_app_files(folder: Path) -> bool:
    """True if the folder holds just the packaged app (safe to delete on uninstall)."""
    return {p.name.lower() for p in folder.iterdir()} <= {EXE_NAME.lower(), "_internal"}


def stale_shortcuts(written: list[Path]) -> list[Path]:
    """Our shortcuts that should not be there: old names, and Startup when it was turned off."""
    return [lnk for lnk in ALL_LNKS if lnk not in written]


def shortcut_paths(startup: bool = True) -> list[Path]:
    return [MENU_LNK] + ([STARTUP_LNK] if startup else [])


# ------------------------------------------------------------------ Windows side effects

def _powershell(script: str, env: dict[str, str]) -> str:
    result = subprocess.run([winutil.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=60, env={**os.environ, **env},
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError(f"PowerShell failed: {result.stderr.strip()[:200]}")
    return result.stdout


def _write_registry(entries) -> None:
    for key, name, value in entries:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
            winreg.SetValueEx(handle, name, 0, winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ, value)


def _registered_app_ids() -> dict[str, str]:
    """{alert id: IconUri} of every alert sender registered for this Windows user."""
    found = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUMID_PARENT) as parent:
            for index in range(winreg.QueryInfoKey(parent)[0]):
                app_id = winreg.EnumKey(parent, index)
                try:
                    with winreg.OpenKey(parent, app_id) as key:
                        found[app_id] = str(winreg.QueryValueEx(key, "IconUri")[0])
                except OSError:
                    pass  # no icon: not one of ours
    except OSError:
        pass
    return found


def _remove_app_ids(app_ids: list[str]) -> None:
    """Their sender registration and Windows' notification settings for them."""
    for app_id in app_ids:
        winutil.delete_registry_tree(rf"{AUMID_PARENT}\{app_id}")
        winutil.delete_registry_tree(rf"{NOTIFICATION_SETTINGS}\{app_id}")


def setup(startup: bool = True) -> list[str]:
    """Register this copy of the app. Returns what was done, for the caller to report."""
    from .icons import fetch_google_icons, write_app_icons

    APP_DIR.mkdir(parents=True, exist_ok=True)
    command = winutil.self_command()
    write_app_icons()  # first: the shortcuts point at app.ico
    fetch_google_icons()  # the banners' Gmail / Calendar / Chat icons (the app retries at start if offline)
    links = shortcut_paths(startup)
    for lnk in links:
        lnk.parent.mkdir(parents=True, exist_ok=True)
    chat = json.loads(_powershell(_SHORTCUTS_PS, {
        "GCN_CHAT": str(CHAT_SHORTCUT), "GCN_LINKS": "|".join(map(str, links)), "GCN_TARGET": command[0],
        "GCN_ARGS": subprocess.list2cmdline(command[1:]), "GCN_DIR": str(APP_DIR),
        "GCN_ICON": str(APP_ICO_FILE)}) or "{}")
    for lnk in stale_shortcuts(links):
        lnk.unlink(missing_ok=True)
    pwa = parse_chat_shortcut(chat.get("t") or "", chat.get("a") or "")
    if pwa:
        user = config.read_user()
        user["chat_pwa"] = pwa
        config.save_user(user)
    _write_registry(registry_entries(command))
    _remove_app_ids(stale_app_ids(_registered_app_ids()))  # the app's alert id before a rename
    done = [f"Chrome Google Chat app found (profile {pwa['profile']})" if pwa
            else "Chrome Google Chat app not found: alerts open Chat in your browser",
            "alert sender and click handler registered",
            "Start menu shortcut" + (" and start at sign-in" if startup else "") + " added"]
    log.info("setup: %s", "; ".join(done))
    return done


def uninstall(purge: bool = False) -> None:
    """Undo setup(). The packaged app also removes its own folder once this process has ended."""
    folder = winutil.install_dir()
    if folder is not None:  # stop the tray, so its files can go
        subprocess.run([winutil.TASKKILL, "/F", "/IM", Path(winutil.self_command()[0]).name, "/FI", f"PID ne {os.getpid()}"],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    for lnk in ALL_LNKS:
        lnk.unlink(missing_ok=True)
    for key in (PROTOCOL_KEY, UNINSTALL_KEY):
        winutil.delete_registry_tree(key)
    _remove_app_ids([AUMID, *stale_app_ids(_registered_app_ids())])
    if folder is not None and not only_app_files(folder):
        log.warning("leaving %s in place: it holds more than the app", folder)
        folder = None
    _remove_after_exit([f for f in (APP_DIR if purge else None, folder) if f is not None and f.is_dir()])
    log.info("uninstalled%s", " (settings and sign-in removed)" if purge else "")


def _remove_after_exit(folders: list[Path]) -> None:
    """Delete folders once this process has ended (the app may be running from one of them).
    A hidden console, not DETACHED_PROCESS: PowerShell with no console at all exits at once
    without running anything. Its own process group keeps it alive after we exit."""
    if not folders:
        return
    subprocess.Popen([winutil.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                      # no timeout: the last "removed" message may stay open a while
                      "Wait-Process -Id $env:GCN_PID -ErrorAction SilentlyContinue; "
                      "foreach ($f in ($env:GCN_DIRS -split '\\|')) { Remove-Item -LiteralPath $f -Recurse -Force }"],
                     cwd=str(Path.home()), env={**os.environ, "GCN_PID": str(os.getpid()),
                                                "GCN_DIRS": "|".join(map(str, folders))},
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)


def run_uninstall(quiet: bool = False, purge: bool = False) -> int:
    """quiet: no questions (keeps settings unless purge)."""
    ask = winutil.message_box
    if not quiet and ask(f"Remove {DISPLAY_NAME} from this PC?", DISPLAY_NAME, winutil.MB_QUESTION) != winutil.IDYES:
        return 1
    purge = purge or (not quiet and ask(
        "Also delete your settings, your Google sign-in on this PC and the linked client file?\n\n"
        "Choose No to keep them for a later re-install.", DISPLAY_NAME, winutil.MB_QUESTION) == winutil.IDYES)
    uninstall(purge)
    if not quiet:
        ask(f"{DISPLAY_NAME} has been removed.", DISPLAY_NAME)
    return 0
