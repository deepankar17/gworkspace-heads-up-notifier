"""macOS counterparts of winutil, under the same names (osutil picks one of the two).

AppKit and Quartz (PyObjC, installed with pystray on macOS) are imported inside the functions
that need them, so the pure helpers below can be tested on any system.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .config import APP_DIR

log = logging.getLogger(__name__)

TRAY_HINT = "Click the bell in the menu bar"  # "…and choose Sign in…"
TRAY_CLICK = "click the bell"  # status line: "Signed out – click the bell → Sign in"
OPEN = "/usr/bin/open"  # by full path: never a copy found on PATH
OSASCRIPT = "/usr/bin/osascript"

# Started programs live on their own: not tied to this process (keyword arguments for Popen).
POPEN_DETACHED = {"start_new_session": True}


def frozen() -> bool:
    """True for the packaged app (inside the .app bundle), False when run from source."""
    return bool(getattr(sys, "frozen", False))


def bundle_of(executable: str) -> Path | None:
    """The .app folder an executable lives in (…/Name.app/Contents/MacOS/exe), else None."""
    path = Path(executable)
    if len(path.parents) >= 3 and path.parent.name == "MacOS" and path.parents[1].name == "Contents" \
            and path.parents[2].suffix == ".app":
        return path.parents[2]
    return None


def install_dir() -> Path | None:
    """The packaged app's .app bundle; None from source."""
    return bundle_of(sys.executable) if frozen() else None


def self_command(*args: str) -> list[str]:
    """Command line that starts this app again (the bundle's executable, or python -m gchat_notifier)."""
    if frozen():
        return [sys.executable, *args]
    return [sys.executable, "-m", "gchat_notifier", *args]


def spawn_self(*args: str, cwd: str | None = None) -> subprocess.Popen:
    """Start another copy of this app (Settings, or the restarted tray) on its own."""
    return subprocess.Popen(self_command(*args), cwd=cwd, close_fds=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **POPEN_DETACHED)


def wait_for_exit(pid: int, timeout_s: float = 20.0) -> None:
    """Wait until process pid has ended (a restart waits for the old copy to let go)."""
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return
        except PermissionError:
            pass  # someone else's process: still there
        time.sleep(0.1)


def lock_path(name: str) -> Path:
    """Lock file for a Windows-style mutex name ("Local\\gchat-notifier-tray")."""
    return APP_DIR / (re.sub(r"[^\w.-]", "_", name.rsplit("\\", 1)[-1]) + ".lock")


TRAY_LOCK = "Local\\gchat-notifier-tray"  # the menu bar app's lock (Windows: its mutex name)


def acquire_single_instance(name: str = TRAY_LOCK):
    """An open, locked file to keep alive, or None if another copy is already running.
    The lock goes with the process, also when it crashes; the file holds its pid."""
    import fcntl

    path = lock_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def release_single_instance(handle) -> None:
    """Let go of a lock from acquire_single_instance before the process ends."""
    handle.close()


def lock_holder(name: str) -> int | None:
    """The pid of the other running copy that holds lock `name`, else None (an old file left
    behind by a copy that ended does not count: its lock went with it)."""
    import fcntl

    try:
        with open(lock_path(name), "r+", encoding="utf-8") as handle:
            try:  # shared and held only for this check: probes never block each other
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:  # held: the file holds its pid
                pid = int(handle.read().strip() or 0)
                return pid if pid and pid != os.getpid() else None
            return None
    except (OSError, ValueError):
        return None


def focus_existing(name: str, title: str) -> None:
    """Bring the copy that holds lock `name` to the front (Settings opened twice)."""
    pid = lock_holder(name)
    if pid is None:
        return
    try:
        from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
    except Exception as exc:  # no pid yet, or it just ended
        log.debug("could not bring %s forward: %s", title, exc)


_DIALOG = """on run argv
    if (item 3 of argv) is "yesno" then
        set choices to {"No", "Yes"}
    else
        set choices to {"OK"}
    end if
    set answer to display dialog (item 1 of argv) with title (item 2 of argv) buttons choices default button (last item of choices) with icon note
    return button returned of answer
end run"""


def _dialog(text: str, title: str, kind: str) -> str:
    """The button chosen ("" if none). Text goes in as arguments, never inside the script."""
    try:
        result = subprocess.run([OSASCRIPT, "-e", _DIALOG, text, title, kind],
                                capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def ask_yes_no(text: str, title: str) -> bool:
    return _dialog(text, title, "yesno") == "Yes"


def inform(text: str, title: str) -> None:
    _dialog(text, title, "ok")


def set_dpi_aware() -> None:
    """Nothing to do: macOS scales windows itself."""


def open_folder(path) -> None:
    """Show a folder in Finder."""
    subprocess.Popen([OPEN, str(path)], close_fds=True)


def open_in_browser(url: str) -> None:
    """Open an https link in the default browser."""
    subprocess.Popen([OPEN, url], close_fds=True)


def run_on_ui(fn) -> None:
    """Run fn on the main thread, where AppKit (the menu bar icon) must be touched."""
    from Foundation import NSThread
    if NSThread.isMainThread():
        fn()
        return
    from PyObjCTools import AppHelper
    AppHelper.callAfter(fn)


# ------------------------------------------------------------------ front app, full screen

def front_title(windows: list, pid: int, app_name: str) -> str:
    """Title of app pid's front window when macOS shares it (only with Screen Recording
    permission), else the app's name: "Google Chat" for the Chat app, "Google Chrome"…
    windows: CGWindowListCopyWindowInfo entries, front to back."""
    for window in windows:
        if window.get("kCGWindowOwnerPID") == pid and window.get("kCGWindowLayer") == 0:
            title = window.get("kCGWindowName")
            if title:
                return str(title)
            break
    return app_name


MENU_BAR_LAYER = 24  # kCGMainMenuWindowLevel
NOTCH_MAX = 50  # points a full-screen app may leave free at the top of a display with a camera notch


def _bounds(window: dict) -> tuple[float, float, float, float]:
    b = window.get("kCGWindowBounds") or {}
    return b.get("X", 0), b.get("Y", 0), b.get("Width", 0), b.get("Height", 0)


def covers_a_display(windows: list, pid: int, displays: list[tuple[float, float, float, float]]) -> bool:
    """True if one of app pid's on-screen windows fills a display (x, y, width, height): a
    full-screen app or a slide show. On a display with a camera notch a full-screen app stays
    below the notch, so a window that spans the whole width down to the bottom also counts
    while that display shows no menu bar; a zoomed window has the menu bar above it."""
    def near(a, b):
        return abs(a - b) <= 1

    menu_bars = [_bounds(w) for w in windows if w.get("kCGWindowLayer") == MENU_BAR_LAYER]
    for window in windows:
        if window.get("kCGWindowOwnerPID") != pid:
            continue
        x, y, w, h = _bounds(window)
        for dx, dy, dw, dh in displays:
            if not (near(x, dx) and near(w, dw) and near(y + h, dy + dh)):
                continue
            if near(y, dy):
                return True  # the whole display
            menu_bar_shown = any(near(mx, dx) and near(my, dy) for mx, my, _, _ in menu_bars)
            if y - dy <= NOTCH_MAX and not menu_bar_shown:
                return True  # full screen below a notch
    return False


def _front_app():
    from AppKit import NSWorkspace
    return NSWorkspace.sharedWorkspace().frontmostApplication()


def _on_screen_windows() -> list:
    import Quartz
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    return list(Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or [])


def _titles_shared() -> bool:
    """macOS shares other apps' window titles only with Screen Recording permission (asking
    for it would show a prompt; this only checks)."""
    try:
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except (ImportError, AttributeError):
        return True  # older macOS: titles are shared


def foreground_title() -> str:
    try:
        app = _front_app()
        if app is None:
            return ""
        name = app.localizedName() or ""
        if not _titles_shared():  # the window list would have no titles: skip asking for it
            return name
        return front_title(_on_screen_windows(), app.processIdentifier(), name)
    except Exception as exc:
        log.debug("front window unknown: %s", exc)
        return ""


def flip_work_area(primary_height: float, visible: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    """AppKit's visible frame (x, y from the bottom, width, height) as (left, top, right,
    bottom) measured from the top of the primary screen, like Windows' work area."""
    x, y, w, h = visible
    return int(x), int(primary_height - (y + h)), int(x + w), int(primary_height - y)


def primary_screen():
    from AppKit import NSScreen
    screens = NSScreen.screens()
    return screens[0] if screens else NSScreen.mainScreen()


def work_area() -> tuple[int, int, int, int]:
    """Primary screen minus the menu bar and the Dock: (left, top, right, bottom), from the top."""
    screen = primary_screen()
    frame, vis = screen.frame(), screen.visibleFrame()
    return flip_work_area(frame.size.height, (vis.origin.x, vis.origin.y, vis.size.width, vis.size.height))


def quiet_now() -> bool:
    """True while the front app runs full screen or shows a slide show. Focus / Do Not Disturb
    cannot be read by apps on macOS, so it does not count."""
    try:
        import Quartz
        app = _front_app()
        if app is None or app.processIdentifier() == os.getpid():
            return False
        err, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
        displays = []
        for display in (ids or [])[:count]:
            r = Quartz.CGDisplayBounds(display)
            displays.append((r.origin.x, r.origin.y, r.size.width, r.size.height))
        return covers_a_display(_on_screen_windows(), app.processIdentifier(), displays)
    except Exception as exc:
        log.debug("full-screen check failed: %s", exc)
        return False


SOUND = "Glass"  # a standard macOS alert sound


def play_alert_sound() -> None:
    try:
        from AppKit import NSSound
        sound = NSSound.soundNamed_(SOUND)
        if sound is not None:
            sound.play()
    except Exception:
        pass


def dark_mode() -> bool:
    try:
        from Foundation import NSUserDefaults
        return NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle") == "Dark"
    except Exception:
        return False


# ------------------------------------------------------------------ tray process

_GURL = int.from_bytes(b"GURL", "big")  # kInternetEventClass and kAEGetURL
_DIRECT_OBJECT = int.from_bytes(b"----", "big")  # keyDirectObject
_url_handler = None  # kept alive for the life of the process


def prepare_tray(on_url) -> None:
    """Menu bar app without a Dock icon, and gchat-notifier: links (Info.plist) handed to
    on_url(link). macOS delivers them to the running app as an Apple event, not as an argument."""
    global _url_handler
    import objc
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
    from Foundation import NSAppleEventManager, NSObject

    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)

    class _URLHandler(NSObject):
        @objc.typedSelector(b"v@:@@")
        def handleURL_withReply_(self, event, _reply):
            try:
                on_url(event.paramDescriptorForKeyword_(_DIRECT_OBJECT).stringValue())
            except Exception:
                log.exception("link not opened")

    _url_handler = _URLHandler.alloc().init()
    NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
        _url_handler, "handleURL:withReply:", _GURL, _GURL)


def bring_to_front() -> None:
    """A window of this (menu bar) app comes forward with a Dock icon while it is open: Settings."""
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyRegular
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
        app.activateIgnoringOtherApps_(True)
    except Exception as exc:
        log.debug("could not come forward: %s", exc)
