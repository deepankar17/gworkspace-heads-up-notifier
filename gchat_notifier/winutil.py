"""Win32 helpers shared by the tray app and the banners (one place for the ctypes prototypes)."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

_ERROR_ALREADY_EXISTS = 183
_SPI_GETWORKAREA = 0x30
# SHQueryUserNotificationState: busy, full-screen game, presentation mode, quiet time
_QUIET_STATES = {2, 3, 4, 6}

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.RegDeleteTreeW.argtypes = [wintypes.HKEY, wintypes.LPCWSTR]
_advapi32.RegDeleteKeyW.argtypes = [wintypes.HKEY, wintypes.LPCWSTR]
# HKEY_CURRENT_USER is (HKEY)(LONG)0x80000001: sign-extended to pointer width, as in C.
_HKCU = wintypes.HKEY(ctypes.c_size_t(-0x7FFFFFFF).value)
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.FindWindowW.restype = wintypes.HWND
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def acquire_single_instance(name: str = "Local\\gchat-notifier-tray"):
    """Returns a handle to keep alive, or None if another copy is already running."""
    handle = _kernel32.CreateMutexW(None, False, name)
    if handle and ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)  # ours to close: kept open, it would hold the lock in this process too
        return None
    return handle or None


def release_single_instance(handle) -> None:
    """Let go of a lock from acquire_single_instance before the process ends."""
    _kernel32.CloseHandle(handle)


# Windows tools by full path: a bare name may be looked up in the current folder first.
SYSTEM32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
POWERSHELL = str(SYSTEM32 / "WindowsPowerShell" / "v1.0" / "powershell.exe")
TASKKILL = str(SYSTEM32 / "taskkill.exe")


def frozen() -> bool:
    """True for the packaged app (the packaged exe), False when run from source."""
    return bool(getattr(sys, "frozen", False))


def install_dir() -> Path | None:
    """The packaged app's own folder; None from source (that folder would be the .venv)."""
    return Path(sys.executable).parent if frozen() else None


def self_command(*args: str) -> list[str]:
    """Command line that starts this app again (the packaged exe, or pythonw -m gchat_notifier)."""
    if frozen():
        return [sys.executable, *args]
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return [str(windowless if windowless.exists() else exe), "-m", "gchat_notifier", *args]


# Started programs live on their own: not tied to this process, no console window.
DETACHED = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP


def spawn_self(*args: str, cwd: str | None = None) -> subprocess.Popen:
    """Start another copy of this app (Settings, or the restarted tray) on its own."""
    return subprocess.Popen(self_command(*args), cwd=cwd, close_fds=True, creationflags=DETACHED)


def wait_for_exit(pid: int, timeout_s: float = 20.0) -> None:
    """Wait until process pid has ended (a restart waits for the old copy to let go)."""
    synchronize = 0x00100000
    handle = _kernel32.OpenProcess(synchronize, False, int(pid))
    if handle:
        _kernel32.WaitForSingleObject(handle, int(timeout_s * 1000))
        _kernel32.CloseHandle(handle)


MB_QUESTION = 0x4 | 0x20  # Yes/No with a question mark
IDYES = 6


def message_box(text: str, title: str, flags: int = 0x40) -> int:
    """A Windows message box in front of everything (default: OK with an information icon)."""
    return user32.MessageBoxW(None, text, title, flags | 0x10000)  # MB_SETFOREGROUND


def delete_registry_tree(key: str) -> None:
    """Remove an HKEY_CURRENT_USER key with everything below it (fine if it is not there)."""
    _advapi32.RegDeleteTreeW(_HKCU, key)  # values and subkeys
    _advapi32.RegDeleteKeyW(_HKCU, key)  # the key itself


def focus_window(title: str) -> None:
    """Bring a top-level window with exactly this title to the front."""
    hwnd = user32.FindWindowW(None, title)
    if hwnd:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def set_dpi_aware() -> None:
    """Crisp banners and tray icon on scaled (125%/150%) displays."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor
    except (OSError, AttributeError):
        try:
            user32.SetProcessDPIAware()
        except (OSError, AttributeError):
            pass


def foreground_window():
    return user32.GetForegroundWindow()


def window_thread(hwnd) -> int:
    """Id of the thread that owns the window (0 if unknown)."""
    return int(user32.GetWindowThreadProcessId(hwnd, None)) if hwnd else 0


def foreground_title() -> str:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def work_area() -> tuple[int, int, int, int]:
    """Primary screen minus the taskbar: (left, top, right, bottom)."""
    rect = wintypes.RECT()
    user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right, rect.bottom


def quiet_now() -> bool:
    """True while presenting, in a full-screen app, or in Windows quiet time."""
    state = ctypes.c_int(0)
    try:
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
    except OSError:
        return False
    return state.value in _QUIET_STATES


# ------------------------------------------------------------------ shared with macutil (see osutil)

TRAY_HINT = "Right-click the tray icon"  # "…and choose Sign in…"
TRAY_CLICK = "right-click"  # status line: "Signed out – right-click → Sign in"
POPEN_DETACHED = {"creationflags": DETACHED}  # keyword arguments for Popen


def focus_existing(name: str, title: str) -> None:
    """Bring the already open copy (its mutex `name`, window `title`) to the front."""
    focus_window(title)


def open_folder(path) -> None:
    os.startfile(path)


def open_in_browser(url: str) -> None:
    os.startfile(url)


def dark_mode() -> bool:
    """Apps use the dark theme (Settings → Personalization → Colors)."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def play_alert_sound() -> None:
    try:
        import winsound
        winsound.PlaySound("Notification.IM",
                           winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass


def run_on_ui(fn) -> None:
    """pystray on Windows may be updated from any thread."""
    fn()


def prepare_tray(on_url) -> None:
    """Nothing to do: links come in as `--open URI` (see install.registry_entries)."""


def bring_to_front() -> None:
    """Nothing to do: settings.run lifts its own window."""
