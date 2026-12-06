"""New versions: is there a newer release on GitHub, and (an installed Windows copy) update to it
in one click.

Only GitHub's public release API is asked, without any sign-in; nothing about you is sent
beyond what any web request carries. The update is the release's own installer: downloaded over
HTTPS from this repository, checked against the SHA-256 that GitHub lists for it, then run with
/quiet. It closes this copy, replaces the program files (settings and sign-in stay where they
are) and starts the new version. A Mac, a portable or a source copy gets the release page
instead.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import requests

from . import __version__, config, osutil

log = logging.getLogger(__name__)

REPO = "deepankar17/gworkspace-heads-up-notifier"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_LATEST = f"https://github.com/{REPO}/releases/latest"  # every download of the newest version
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"  # the only place an installer comes from
SETUP_ASSET = f"{config.FILE_NAME}Setup.exe"
DOWNLOAD_DIR = config.APP_DIR / "update"
VERSION_FILE = config.APP_DIR / "version.txt"  # the version that ran last: "Updated to …" once
UPDATE_LOCK = "Local\\gchat-notifier-update"  # held while one copy of the app downloads and starts an update
MAX_SETUP_BYTES = 300 * 1024 * 1024
TIMEOUT = 30
HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": f"{config.FILE_NAME}/{__version__}"}
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
_SHA256 = re.compile(r"sha256:([0-9a-f]{64})")


class UpdateError(Exception):
    """Why a check or an update did not work, in words for a banner (a sentence, without its full stop)."""


class UpdateBusy(UpdateError):
    """Another copy of the app (the tray, or Settings) is updating already."""


@dataclass(frozen=True)
class Release:
    version: str  # "1.2.0"
    page: str  # its page on GitHub: what is new, and every download
    setup_url: str = ""  # the Windows installer; "" when the release has none we can trust
    setup_sha256: str = ""


def parse_version(text) -> tuple[int, int, int] | None:
    match = _VERSION.fullmatch(text.strip()) if isinstance(text, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def is_newer(version: str, than: str = __version__) -> bool:
    new, now = parse_version(version), parse_version(than)
    return bool(new and now and new > now)


def release_page(version: str) -> str:
    return f"https://github.com/{REPO}/releases/tag/v{version}"


def latest(get=requests.get) -> Release:
    """The newest published release (drafts and pre-releases are never "latest")."""
    try:
        response = get(LATEST_API, headers=HEADERS, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise UpdateError(f"GitHub could not be reached ({exc.__class__.__name__})") from exc
    if response.status_code != 200:
        raise UpdateError(f"GitHub returned {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise UpdateError("GitHub's answer was not understood") from exc
    version = parse_version(data.get("tag_name")) if isinstance(data, dict) else None
    if version is None:
        raise UpdateError("GitHub's answer was not understood")
    text = ".".join(map(str, version))
    setup_url = setup_sha256 = ""
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict) or asset.get("name") != SETUP_ASSET:
            continue
        url, digest = asset.get("browser_download_url"), asset.get("digest")
        sha = _SHA256.fullmatch(digest) if isinstance(digest, str) else None
        if isinstance(url, str) and url.startswith(DOWNLOAD_PREFIX) and sha:
            setup_url, setup_sha256 = url, sha.group(1)
    return Release(text, release_page(text), setup_url, setup_sha256)


def can_install(release: Release) -> bool:
    """One-click update: the installed Windows app, and a release with an installer we can check."""
    here = None if config.MAC else osutil.install_dir()  # None when run from source
    if here is None or not release.setup_url:
        return False
    try:
        return here.resolve() == config.INSTALL_DIR.resolve()
    except OSError:
        return False


def download(release: Release, folder: Path = DOWNLOAD_DIR, get=requests.get) -> Path:
    """The release's installer, saved only if its SHA-256 is the one GitHub lists."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / SETUP_ASSET
    part = target.with_suffix(".part")
    digest, size = hashlib.sha256(), 0
    try:
        with get(release.setup_url, headers={"User-Agent": HEADERS["User-Agent"]}, stream=True,
                 timeout=TIMEOUT) as response:
            if response.status_code != 200:
                raise UpdateError(f"The download failed: GitHub returned {response.status_code}")
            with open(part, "wb") as out:
                for chunk in response.iter_content(1 << 16):
                    size += len(chunk)
                    if size > MAX_SETUP_BYTES:
                        raise UpdateError("The download is far larger than an installer")
                    digest.update(chunk)
                    out.write(chunk)
        if digest.hexdigest() != release.setup_sha256:
            raise UpdateError("The download did not match GitHub's checksum")
        os.replace(part, target)
    except requests.RequestException as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"The download stopped ({exc.__class__.__name__})") from exc
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return target


def run_installer(setup: Path, startup: bool) -> None:
    """Start the installer on its own: it closes this app, replaces it and starts the new one.
    startup: keep starting at sign-in (the installer's /quiet would otherwise turn it on)."""
    args = [str(setup), "/quiet"] + ([] if startup else ["/nostartup"])
    subprocess.Popen(args, cwd=str(setup.parent), close_fds=True, **osutil.POPEN_DETACHED)


def install_release(release: Release) -> None:
    """Download the installer, check it and start it: it closes every copy of this app (the tray
    and its windows), updates and starts the new version. Only where can_install(release).
    One download at a time across the tray and Settings (each may start one). Every failure is
    an UpdateError, in words for the user."""
    lock = None
    try:
        lock = osutil.acquire_single_instance(UPDATE_LOCK)
        if lock is None:
            raise UpdateBusy("An update is already running")
        setup = download(release)
        from . import install  # Windows only, like can_install()
        run_installer(setup, startup=install.STARTUP_LNK.exists())
    except UpdateError:
        raise
    except Exception as exc:  # saving or starting the installer, or anything unforeseen
        log.exception("update to %s failed", release.version)
        raise UpdateError(f"The installer could not be saved or started ({exc.__class__.__name__})") from exc
    finally:  # also once the installer has started: one that dies early must not block the next try
        if lock is not None:
            osutil.release_single_instance(lock)


def clean_downloads() -> None:
    """An installer from an earlier update is no longer needed."""
    shutil.rmtree(DOWNLOAD_DIR, ignore_errors=True)


def installer_error() -> str | None:
    """Why the last update's installer failed (it starts the app again and leaves this note), once."""
    try:
        text = config.SETUP_ERROR_FILE.read_text(encoding="utf-8").strip().rstrip(".")  # the banner adds its own
        config.SETUP_ERROR_FILE.unlink()
    except OSError:
        return None
    return text[:300] or "The installer stopped"


def previous_version() -> str | None:
    """The version that ran before this one, when it changed (and note this one)."""
    try:
        before = VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        before = None
    if before == __version__:
        return None
    try:
        config.write_atomic(VERSION_FILE, __version__.encode("utf-8"))
    except OSError as exc:
        log.warning("version not noted: %s", exc)
    return before
