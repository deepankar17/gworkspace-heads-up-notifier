"""GWorkspaceHeadsUpNotifierSetup.exe: install GWorkspaceHeadsUpNotifier for the current Windows user.

No admin rights: the app goes to %LOCALAPPDATA%\\Programs\\GWorkspaceHeadsUpNotifier, and the
installed app registers itself (``GWorkspaceHeadsUpNotifier.exe --setup``): shortcuts, alert sender name,
click handler and its entry under Installed apps. Running it again updates in place and keeps
your settings and sign-in. The app it installs travels inside this file as payload.zip.
"""

# Only the app's config module is used (names and folders; standard library only). All
# registration is the installed app's own `--setup`.
import ctypes
import os
import shutil
import subprocess
import sys
import time
import winreg
import zipfile
from pathlib import Path

from gchat_notifier.config import APP_DIR as DATA_DIR
from gchat_notifier.config import DISPLAY_NAME as APP_NAME
from gchat_notifier.config import EXE_NAME as EXE
from gchat_notifier.config import INSTALL_DIR  # unchanged, so updates replace it
from gchat_notifier.config import SETUP_ERROR_FILE

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\GChatNotifier"  # = install.UNINSTALL_KEY
NO_WINDOW = 0x08000000
DETACHED = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
MB_OK, MB_YESNOCANCEL, MB_ICONINFO, MB_ICONQUESTION, MB_ICONERROR = 0x0, 0x3, 0x40, 0x20, 0x10
IDYES, IDNO = 6, 7


def message(text: str, buttons: int = MB_OK, icon: int = MB_ICONINFO) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, f"{APP_NAME} setup", buttons | icon | 0x10000)


def stop_app(exe_name: str = EXE) -> None:
    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"  # not from Downloads
    subprocess.run([str(taskkill), "/F", "/IM", exe_name], capture_output=True, creationflags=NO_WINDOW)


def previous_install() -> tuple[Path, str] | None:
    """(folder, exe name) of an installed copy under another folder (an earlier name of the app),
    read from its Installed apps entry, whose id never changes."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            folder = Path(winreg.QueryValueEx(key, "InstallLocation")[0])
            exe = Path(winreg.QueryValueEx(key, "DisplayIcon")[0]).name
    except OSError:
        return None
    if folder == INSTALL_DIR or not exe.lower().endswith(".exe"):
        return None
    return folder, exe


def remove_previous_install() -> Path | None:
    """Stop and remove a copy installed under an earlier name, if it holds only the app.
    Returns its folder if it could not be removed (for the user to delete by hand)."""
    previous = previous_install()
    if previous is None:
        return None
    folder, exe = previous
    stop_app(exe)
    if not folder.is_dir():
        return None
    if {p.name.lower() for p in folder.iterdir()} <= {exe.lower(), "_internal"}:
        for attempt in range(10):
            try:
                shutil.rmtree(folder)
                return None
            except OSError:
                time.sleep(0.5)
    return folder


def replace_files(payload: Path) -> None:
    """Remove the previous version (only if it is ours) and unpack this one."""
    if INSTALL_DIR.exists():
        if any(INSTALL_DIR.iterdir()) and not (INSTALL_DIR / EXE).exists():
            raise RuntimeError(f"{INSTALL_DIR} holds other files; not replacing it.")
        for attempt in range(10):  # the old tray may need a moment to let go of its files
            try:
                shutil.rmtree(INSTALL_DIR)
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("The running copy could not be closed. Quit it from its tray icon and try again.")
    with zipfile.ZipFile(payload) as archive:
        archive.extractall(INSTALL_DIR)  # extractall keeps every file inside INSTALL_DIR


def quiet_failure(exc: Exception) -> None:
    """/quiet (an update from the app, or IT) has no one to show the error to: note it for the app,
    and start whichever copy is in place again, since stop_app() has already closed it."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETUP_ERROR_FILE.write_text(str(exc), encoding="utf-8")
    except OSError:
        pass
    exe = INSTALL_DIR / EXE
    if exe.exists():
        try:
            subprocess.Popen([str(exe)], cwd=str(DATA_DIR), creationflags=DETACHED, close_fds=True)
        except OSError:
            pass


def main(argv: list[str]) -> int:
    """/quiet: no questions or messages (for IT deployment); /nostartup: no start at sign-in."""
    flags = {a.lower().lstrip("/-") for a in argv}
    quiet = "quiet" in flags
    if quiet:
        choice = IDNO if "nostartup" in flags else IDYES
    else:
        choice = message(
            f"Install {APP_NAME} for your Windows account? No admin rights are needed.\n\n"
            "Start it automatically when you sign in to Windows?\n\n"
            "Yes: install, and start at sign-in\nNo: install; I start it from the Start menu\n"
            "Cancel: do not install", MB_YESNOCANCEL, MB_ICONQUESTION)
    if choice not in (IDYES, IDNO):
        return 1
    try:
        stop_app()
        leftover = remove_previous_install()
        replace_files(Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "payload.zip")
        exe = INSTALL_DIR / EXE
        args = [str(exe), "--setup"] + ([] if choice == IDYES else ["--no-startup"])
        if subprocess.run(args, timeout=180).returncode:
            raise RuntimeError("Registering the app failed; see gchat-notifier-cli.log in "
                               f"{DATA_DIR}.")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([str(exe)], cwd=str(DATA_DIR), creationflags=DETACHED, close_fds=True)
    except Exception as exc:  # show it: there is no console to read
        if quiet:
            quiet_failure(exc)
        else:
            message(f"Setup did not finish:\n\n{exc}", icon=MB_ICONERROR)
        return 2
    if quiet:
        return 0
    first_run = not (DATA_DIR / "client_secret.json").exists()
    message(f"{APP_NAME} is installed and running (its icon is in the taskbar corner, under ^).\n\n"
            + ("Its Settings window opens now: link your Google Cloud client file and sign in."
               if first_run else "Your settings and sign-in were kept.")
            + (f"\n\nThe previous version's folder could not be removed; you can delete it:\n{leftover}"
               if leftover else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
