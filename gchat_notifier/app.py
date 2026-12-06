"""Tray icon + background poller."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import pystray
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession

from . import __version__, auth, config, icons, launcher, osutil, update
from . import parked as parked_list
from .calendar_watch import CALENDAR_SCOPE, CalendarClient, CalendarWatcher
from .calendar_watch import GROUP_PREFIX as CALENDAR_GROUP
from .chat_client import OFFLINE, ApiError, ChatClient
from .config import APP_DIR, AUMID, CLIENT_SECRET_FILE, CONFIG_FILE, DISPLAY_NAME, TOKEN_FILE
from .mail import GMAIL_SCOPE, MailClient, MailWatcher
from .watcher import Alert, PollResult, Watcher

log = logging.getLogger(__name__)

MAX_BACKOFF = 300.0
RESTART_KEYS = ("popup_position",)  # banner thread built at start: a change restarts the app
SIGNIN_RECHECK = 60.0  # while waiting for a sign-in (Settings may finish it at any time)
SIGNIN_REMIND = 3600.0  # still signed out: the "sign in again" banner comes back this often
SIGNIN_GROUP = "signin"  # the sign-in banner's group: cleared once connected again
UPDATE_FIRST_CHECK = 60.0  # after start: let sign-in and the first polls go first
UPDATE_EVERY = 24 * 3600.0  # then once a day (Settings can turn it off; the tray menu checks at once)
UPDATE_GROUP = "update"
OFFLINE_MAX_BACKOFF = 60.0  # resume quickly once the network is back
MAX_TOASTS_PER_POLL = 4  # only for Windows toasts; banners stack and keep everything
# The Chat window's title never names the open conversation, so "Chat is in front" cannot tell
# whether you saw a message. Its alert waits this long, then shows only if still unread.
HOLD_SECONDS = 15.0
HOLD_GIVE_UP_SECONDS = 300.0  # Google unreachable this long: show it rather than lose it


def _backoff(delay: float, error: ApiError | None = None) -> float:
    """Double the wait (at least Retry-After), capped lower when simply offline."""
    cap = OFFLINE_MAX_BACKOFF if error is not None and error.status == OFFLINE else MAX_BACKOFF
    return min(cap, max((error.retry_after if error else None) or 0, delay * 2))


@dataclass
class _Source:
    """An optional extra source (email, calendar) next to Chat. Its failures never stop Chat:
    it backs off on its own, and a refusal turns only this source off, with a note."""
    name: str  # "email" | "calendar", for menu text
    scope: str
    config_key: str  # on/off switch in config.json
    status: str  # suffix of the tray status line
    watcher: Any = None
    account: str = ""  # email the watcher belongs to (reused only for the same account)
    note: str = ""  # why it is not running, shown in the tray menu
    needs_signin: bool = False  # access not granted yet: the menu offers a sign-in
    parked: tuple = (None, "")  # (watcher, account) kept across a reconnect
    delay: float = 0.0  # own back-off while Google throttles this API
    next_at: float = 0.0

    def stop(self, note: str = "", needs_signin: bool = False) -> None:
        self.watcher, self.note, self.needs_signin = None, note, needs_signin


class App:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.stop = threading.Event()
        self.wake = threading.Event()
        self._signin_lock = threading.Lock()
        self._update: update.Release | None = None  # a newer version on GitHub, once seen
        self._check_update_now = threading.Event()  # the tray menu's "Check for updates"
        self._updating = threading.Lock()  # one download and installer at a time
        self.paused_until = 0.0
        self.state = "starting"  # ok | paused | signin | error | starting
        self.status = "Starting…"
        self.unread = 0
        self.watcher: Watcher | None = None
        self.sources = {  # calendar first: its reminders are time-bound and come from a cache
            "calendar": _Source("calendar", CALENDAR_SCOPE, "calendar_alerts", " + Calendar"),
            "mail": _Source("email", GMAIL_SCOPE, "email_alerts", " + Inbox"),
        }
        self._gmail_regex = ""  # Gmail window of the signed-in account (set on connect)
        self._base = icons.app_icon()  # the tray bell
        self._icon_lock = threading.Lock()  # tray, poller and sign-in threads all update the icon
        self._last_icon_key = None
        self._last_tip = None
        # The Chat watcher kept across a reconnect to the same account, so messages that
        # arrive while signed out or offline still alert (a fresh watcher's first poll is silent).
        self._parked_chat: Watcher | None = None
        self._next_signin_notice = 0.0  # when "sign in again" may show (again); 0: none shown yet
        self._signed_out = False  # signed out on purpose: no "sign in again" notices
        self._signing_out: threading.Thread | None = None  # removing and revoking the token
        self._held: list[tuple[float, float, Alert]] = []  # Chat alerts held back: (check at, held since, alert)
        self._files = self._settings_files()  # what Settings may change, seen at start
        self._settings_offered = False  # opened Settings once on a first run (no client file)
        self._parked_unread, self._parked_stamp = 0, None  # Parked list: unread count, file stamp
        self.toaster = None  # Windows notification centre; macOS has only the banners
        if not osutil.MAC:
            try:
                from .toast import Toaster
                self.toaster = Toaster(AUMID)
            except Exception as exc:
                log.error("toasts unavailable: %s", exc)
        self.popups = None
        if cfg["popup_position"] == "top-right":
            try:
                if osutil.MAC:
                    from .popup_mac import MacPopupManager as PopupManager
                else:
                    from .popup import PopupManager
                self.popups = PopupManager(
                    on_click=lambda url: launcher.open_url(self.cfg, url),
                    sound=bool(cfg["sound"]),
                    icon_images=icons.banner_icons(cfg),
                    hold=self._holds_banner,
                    on_park=self._park_banner,
                    nudge_minutes=cfg["nudge_minutes"])
                if self.popups.failed:
                    self.popups = None
            except Exception as exc:
                log.error("top-right banners unavailable, using Windows pop-ups: %s", exc)
                self.popups = None
        self.icon = pystray.Icon("gchat-notifier", icons.render(self._base, 0, "paused"),
                                 DISPLAY_NAME, menu=self._menu())

    # Convenience views of the two optional sources' watchers.
    @property
    def mail(self) -> MailWatcher | None:
        return self.sources["mail"].watcher

    @mail.setter
    def mail(self, watcher) -> None:
        self.sources["mail"].watcher = watcher

    @property
    def calendar(self) -> CalendarWatcher | None:
        return self.sources["calendar"].watcher

    @calendar.setter
    def calendar(self, watcher) -> None:
        self.sources["calendar"].watcher = watcher

    # ---------------------------------------------------------------- tray

    def _menu(self) -> pystray.Menu:
        item = pystray.MenuItem

        def note_item(source: _Source):
            return item(lambda _: source.note, None, enabled=False, visible=lambda _: bool(source.note))

        return pystray.Menu(
            item("Open Google Chat", lambda: launcher.open_url(self.cfg), default=True),
            item(lambda _: self.status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            item("Pause chat & email alerts for 1 hour", self._pause, visible=lambda _: not self._paused()),
            item("Resume alerts", self._resume, visible=lambda _: self._paused()),
            item("Sign in…", self._start_sign_in, visible=lambda _: self.state == "signin"),
            *(note_item(source) for source in self.sources.values()),
            item(lambda _: self._extra_access_label(), self._start_sign_in,
                 visible=lambda _: any(s.needs_signin for s in self.sources.values())),
            item("Check now", lambda: self.wake.set()),
            item(lambda _: f"Parked notifications ({self._parked_unread})…" if self._parked_unread
                 else "Parked notifications…", lambda: self._spawn_window("--parked", self._refresh_parked)),
            item("Settings…", self._open_settings),
            item(lambda _: f"Update to version {self._update.version}…" if self._update else "Check for updates",
                 self._update_menu),
            # Always shown with banners on: pystray builds the menu ahead of time, so a count-based
            # visibility would lag behind banners appearing and being closed.
            item("Clear banners", lambda: self.popups.clear_all(), visible=lambda _: bool(self.popups)),
            pystray.Menu.SEPARATOR,
            item("Sign out", self._sign_out, visible=lambda _: self.state != "signin"),
            item("Open settings folder", lambda: osutil.open_folder(APP_DIR)),
            item("Quit", self._quit),
        )

    # ---------------------------------------------------------------- parked banners

    def _park_banner(self, banner) -> None:
        """Banner thread: Park was clicked. Raises if it could not be saved (the banner then stays).
        The tray count is updated off this thread, so the banners never wait on the menu."""
        entries = parked_list.add(banner)
        threading.Thread(target=self._refresh_parked, args=(entries,), name="parked-count", daemon=True).start()

    def _refresh_parked(self, entries=None) -> None:
        """The tray item's unread count. The Parked window and "read elsewhere" change the file
        too: the poller sees its stamp move."""
        self._parked_stamp = parked_list.mtime()
        unread = parked_list.unread_count(entries)
        if unread != self._parked_unread:
            self._parked_unread = unread
            try:
                self.icon.update_menu()  # pystray builds the menu ahead of time
            except Exception:  # not shown yet
                pass

    def _mark_parked_read(self, groups) -> None:
        """Conversations or emails read elsewhere: mark their parked items read (they stay listed)."""
        try:
            if parked_list.mark_read_groups(groups):
                self._refresh_parked()
        except OSError as exc:  # busy or unwritable: they stay unread until you mark them
            log.warning("parked items not marked read: %s", exc)

    def _extra_access_label(self) -> str:
        names = " + ".join(s.name for s in self.sources.values() if s.needs_signin)
        return f"Turn on {names} alerts (sign in)…"

    def _paused(self) -> bool:
        return time.time() < self.paused_until

    def _holds_banner(self, banner) -> bool:
        """A banner that comes back (snoozed, or held while you presented) waits while alerts are
        paused, as new ones are dropped then; calendar ones and the app's own notices (sign in
        again) never wait."""
        return self._paused() and banner.source not in ("calendar", "app")

    def _pause(self):
        self.paused_until = time.time() + 3600
        self._refresh_icon()

    def _resume(self):
        self.paused_until = 0.0
        self._refresh_icon()

    def _quit(self):
        self.stop.set()
        self.wake.set()
        osutil.run_on_ui(self.icon.stop)

    def _sign_out(self):
        self._signing_out = threading.Thread(target=auth.sign_out, name="sign-out", daemon=True)
        self._signing_out.start()  # revoke off the tray thread
        self.watcher = None  # the worker drops any poll that was in flight with the old session
        self._parked_chat = None  # the next account starts fresh
        for source in self.sources.values():
            source.stop()
            source.parked = (None, "")
        self.unread = 0
        self._held = []
        if self.popups:
            self.popups.clear_all()  # banners belong to the account that just signed out
        self._signed_out = True  # the user did this on purpose; no "sign in needed" alert
        self._set("signin", f"Signed out – {osutil.TRAY_CLICK} → Sign in")
        self.wake.set()

    def _set(self, state: str, status: str) -> None:
        self.state, self.status = state, status
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        with self._icon_lock:
            shown = "paused" if (self.state == "ok" and self._paused()) else self.state
            if shown == "starting":
                shown = "paused"
            # Re-render the image only when it would look different: pystray writes a temp .ico
            # and reloads the icon handle each time.
            key = (shown, self.unread)
            if key != self._last_icon_key:
                self._last_icon_key = key
                image = icons.render(self._base, self.unread, shown)
                osutil.run_on_ui(lambda: setattr(self.icon, "icon", image))
            tip = f"{DISPLAY_NAME} – {self.unread} unread" if shown in ("ok", "paused") else DISPLAY_NAME
            if shown == "paused" and self._paused():
                tip += " (alerts paused)"
            elif shown in ("signin", "error"):
                tip = f"{DISPLAY_NAME}: {self.status}"
            if (tip, self.status) != self._last_tip:  # status text lives in the menu
                self._last_tip = (tip, self.status)
                osutil.run_on_ui(lambda: (setattr(self.icon, "title", tip[:127]), self.icon.update_menu()))

    # ---------------------------------------------------------------- sign-in

    def _start_sign_in(self):
        threading.Thread(target=self._sign_in, name="sign-in", daemon=True).start()

    def _sign_in(self):
        if not self._signin_lock.acquire(blocking=False):
            return
        try:
            self._set("signin", "Waiting for sign-in in Chrome…")
            auth.sign_in(self.cfg)
            self._files = self._settings_files()  # our own sign-in: not a change from Settings
            self._on_signed_in()
        except auth.SignInError as exc:
            log.warning("%s", exc)
            self._set("signin", f"Sign-in failed: {exc}"[:100])
            if exc.reason == "no_client_file":
                self._open_settings()
        finally:
            self._signin_lock.release()

    # ---------------------------------------------------------------- settings

    def _on_signed_in(self) -> None:
        self._signed_out = False
        self._park()  # reconnect with the new token (and any newly granted access)
        self._set("starting", "Signed in, connecting…")
        self.wake.set()

    def _open_settings(self) -> None:
        # When it closes: apply what was changed at once, even while waiting for sign-in.
        self._spawn_window("--settings", self.wake.set)

    @staticmethod
    def _spawn_window(flag: str, on_close) -> None:
        """Open one of the app's windows (Settings, Parked) as its own process; on_close() once it closes."""
        try:
            window = osutil.spawn_self(flag, cwd=str(APP_DIR))
        except OSError as exc:
            log.error("%s window could not start: %s", flag, exc)
            return

        def when_closed():
            window.wait()
            on_close()

        threading.Thread(target=when_closed, name=f"{flag[2:]}-wait", daemon=True).start()

    @staticmethod
    def _settings_files() -> tuple:
        stamps = []
        for path in (CONFIG_FILE, CLIENT_SECRET_FILE, TOKEN_FILE):
            try:
                stamps.append(path.stat().st_mtime_ns)
            except OSError:
                stamps.append(None)
        return tuple(stamps)

    def _apply_settings_files(self) -> None:
        """Pick up what the Settings window (another process) wrote since the last poll."""
        files = self._settings_files()
        if files == self._files:
            return
        (old_cfg, _, old_token), self._files = self._files, files
        if files[0] != old_cfg:
            self._reload_config()
        if files[2] != old_token:  # signed in or out in Settings
            if files[2] is None:
                self._sign_out()
            else:
                self._on_signed_in()
        elif files[1] is not None and files[2] is None and self.state == "signin":
            self._set("signin", "Client linked – sign in from Settings")

    def _reload_config(self) -> None:
        try:  # half-written or mistyped: keep what runs now (config.load would fall back to defaults)
            config.read_user(strict=True)
        except (OSError, ValueError) as exc:
            log.warning("config.json unreadable, keeping the current settings: %s", exc)
            return
        new = config.load()
        old = dict(self.cfg)
        if any(new[k] != old[k] for k in RESTART_KEYS):
            self._restart()
            return
        self.cfg.update(new)  # in place: the watchers share this dict, and it is never empty
        if self.popups:
            self.popups.configure(bool(new["sound"]), new["nudge_minutes"])
        changed = [s.config_key for s in self.sources.values() if new[s.config_key] != old[s.config_key]]
        if changed and self.watcher is not None:
            self._park()  # reconnect: sources follow their new on/off switches
        log.info("settings applied (%s)", ", ".join(changed) if changed else "live")
        self._refresh_icon()

    def _restart(self) -> None:
        log.info("restarting to apply settings")
        try:
            osutil.spawn_self("--wait-for", str(os.getpid()), cwd=str(APP_DIR))
        except OSError as exc:
            log.error("restart failed: %s", exc)
            return
        self._quit()

    def _park(self) -> None:
        """Stop polling but keep the watchers, to carry on if the same account comes back."""
        if self.watcher is not None:
            self._parked_chat = self.watcher
            for source in self.sources.values():
                source.parked = (source.watcher, source.account)
        self.watcher = None

    def _need_sign_in(self, reason: str, settings: bool = False) -> None:
        """Stop polling and say so: a banner at once, then every hour until signed in again
        (closed, missed or held back while you presented, it is not the last word). A click on
        it starts the sign-in (or opens Settings when no client file is linked yet)."""
        self._park()
        if self._signin_lock.locked():
            return  # the sign-in page is open in Chrome: its status stays, no banner to sign in
        self._set("signin", reason)
        now = time.time()
        if self._signed_out or now < self._next_signin_notice:
            return  # signed out on purpose, or said within the hour
        self._next_signin_notice = now + SIGNIN_REMIND
        log.warning("sign-in needed: %s", reason)
        if not (self.toaster or self.popups):
            return
        action, menu_item, do = ((self._open_settings, "Settings…", "open Settings") if settings
                                 else (self._start_sign_in, "Sign in…", "sign in again"))
        # A Windows toast's click can only open a page: it says where to go instead.
        body = f"Click here to {do}" if self.popups else f"{osutil.TRAY_HINT} and choose {menu_item}"
        self._clear_group(SIGNIN_GROUP)  # the reminder replaces the last one, never a second
        self._notice(reason, body, "signin", group=SIGNIN_GROUP, action=action)

    def _clear_group(self, group: str) -> None:
        """Take a group's banners and Windows notifications away (read elsewhere, or no longer true)."""
        if self.toaster:
            self.toaster.clear_group(group)
        if self.popups:
            self.popups.clear_group(group)

    # ---------------------------------------------------------------- worker

    def run(self) -> None:
        self.icon.run(setup=self._setup)

    def _setup(self, icon) -> None:
        icon.visible = True
        self._refresh_parked()
        threading.Thread(target=self._worker, name="poller", daemon=True).start()
        if self.popups:  # off the start-up path: banners use drawn icons until Google's arrive
            threading.Thread(target=self._fetch_icons, name="icons", daemon=True).start()
        threading.Thread(target=self._updates, name="updates", daemon=True).start()

    # ---------------------------------------------------------------- new versions

    def _updates(self) -> None:
        """Say so once after an update; then look for a newer version a minute after start and
        once a day (if Settings allows), or at once from the tray menu."""
        before = update.previous_version()
        failed = update.installer_error()
        if failed:
            self._update_failed(failed, update.RELEASES_LATEST)
        elif before and update.is_newer(__version__, than=before):
            page = update.release_page(__version__)
            # a Windows toast's click can only open Google's pages
            body = "Click here to see what's new" if self.popups else "Your settings and sign-in stayed."
            self._update_notice(f"Updated to version {__version__}", body, lambda: osutil.open_in_browser(page))
        asked = self._check_update_now.wait(UPDATE_FIRST_CHECK)
        update.clean_downloads()  # an earlier update's installer: it has finished by now
        while not self.stop.is_set():
            self._check_update_now.clear()
            if asked or self.cfg["check_for_updates"]:
                self._check_for_update(asked)
            asked = self._check_update_now.wait(UPDATE_EVERY)

    def _check_for_update(self, asked: bool) -> None:
        """asked: from the tray menu, so the answer is shown even when there is nothing new."""
        try:
            release = update.latest()
        except update.UpdateError as exc:
            log.info("update check failed: %s", exc)
            if asked:
                self._update_notice("Could not check for updates", f"{exc}. Please try again later.")
            return
        if not update.is_newer(release.version):
            log.info("up to date (%s; latest %s)", __version__, release.version)
            if asked:
                self._update_notice("You have the latest version", f"Version {__version__}")
            return
        new = self._update is None or self._update.version != release.version
        self._update = release
        osutil.run_on_ui(self.icon.update_menu)  # "Check for updates" becomes "Update to version …"
        if (new or asked) and not self._updating.locked():  # not over the "Updating…" banner
            log.info("version %s is available", release.version)
            self._offer_update(release)

    def _update_notice(self, title: str, body: str, action=None) -> None:
        """The one update banner: each replaces the one before."""
        self._clear_group(UPDATE_GROUP)
        self._notice(title, body, "update", group=UPDATE_GROUP, action=action)

    def _offer_update(self, release: update.Release) -> None:
        if not self.popups:  # a Windows toast's click can only open a page
            body = f"{osutil.TRAY_HINT} and choose Update to version {release.version}…"
        elif update.can_install(release):
            body = "Click here to update. Your settings and sign-in stay."
        else:
            body = "Click here to download it"
        self._update_notice(f"Version {release.version} is available", body, lambda: self._get_update(release))

    def _update_menu(self) -> None:
        if self._update is None:
            self._check_update_now.set()
        else:
            self._get_update(self._update)

    def _get_update(self, release: update.Release) -> None:
        """Update in one click where the installer can, else open the release page to download it."""
        if update.can_install(release):
            self._start_update(release)
        else:
            osutil.open_in_browser(release.page)

    def _start_update(self, release: update.Release) -> None:
        threading.Thread(target=self._install_update, args=(release,), name="update", daemon=True).start()

    def _install_update(self, release: update.Release) -> None:
        """Download the installer, check it, and start it: it closes this app and starts the new one."""
        if not self._updating.acquire(blocking=False):
            return  # already downloading
        try:
            self._update_notice(f"Updating to version {release.version}",
                                "Downloading. The app restarts by itself in a minute.")
            setup = update.download(release)
            from . import install  # Windows only, like can_install()
            update.run_installer(setup, startup=install.STARTUP_LNK.exists())
            log.info("installer for version %s started", release.version)
            return
        except update.UpdateError as exc:
            log.warning("update to %s failed: %s", release.version, exc)
            reason = str(exc)
        except Exception as exc:  # saving or starting the installer, or anything unforeseen: never leave
            log.exception("update to %s failed", release.version)  # "Updating…" up with nothing happening
            reason = f"The installer could not be saved or started ({exc.__class__.__name__})"
        finally:
            self._updating.release()
        self._update_failed(reason, release.page)

    def _update_failed(self, reason: str, page: str) -> None:
        if self.popups:
            body = f"{reason}. Click here to download it yourself."
        else:  # a Windows toast's click can only open Google's pages
            item = f"Update to version {self._update.version}…" if self._update else "Check for updates"
            body = f"{reason}. {osutil.TRAY_HINT} and choose {item} to try again."
        self._update_notice("The update did not work", body, lambda: osutil.open_in_browser(page))

    def _fetch_icons(self) -> None:
        if icons.fetch_google_icons() and self.popups:
            self.popups.set_icons(icons.banner_icons(self.cfg))

    def _sleep(self, seconds: float) -> None:
        self.wake.wait(seconds)
        self.wake.clear()

    def _worker(self) -> None:
        delay = float(self.cfg["poll_seconds"])
        while not self.stop.is_set():
            delay = self._tick(delay)
            self._sleep(delay)

    def _tick(self, delay: float) -> float:
        """One round of the poller. Never raises: an escaped exception would end the thread
        and leave the tray showing a stale status with no alerts."""
        try:
            self._apply_settings_files()
            if parked_list.mtime() != self._parked_stamp:  # the Parked window opened, marked or removed some
                self._refresh_parked()
            if self.watcher is None and not self._connect():
                return delay if self.state != "signin" else SIGNIN_RECHECK
            watcher = self.watcher
            if watcher is None:
                return 0
            wait = self._poll_once(watcher, delay)
            # Wake for the next meeting reminder even while Chat is backed off, and for the
            # read check of a held Chat alert.
            calendar = self.calendar
            dues = [calendar.next_due() if calendar is not None else None,
                    min(h[0] for h in self._held) - time.time() if self._held else None]
            return min([wait] + [max(1.0, d) for d in dues if d is not None])
        except Exception:
            log.exception("poller round failed")
            try:
                self._set("error", "Unexpected error – see log")
            except Exception:
                pass
            return MAX_BACKOFF

    def _connect(self) -> bool:
        if self._signing_out is not None and self._signing_out.is_alive():
            return False  # the token being removed must not sign us straight back in
        creds = auth.load_credentials()
        if creds is None:
            if not CLIENT_SECRET_FILE.exists():  # first run: nothing linked yet
                self._need_sign_in("Link your Google Cloud client in Settings", settings=True)
                if not self._settings_offered:
                    self._settings_offered = True
                    self._open_settings()
            else:
                self._need_sign_in("Sign in needed")
            return False
        session = AuthorizedSession(creds)  # shared by the Chat, People, Gmail and Calendar clients
        client = ChatClient(session)
        try:
            me = client.whoami()
        except RefreshError:
            self._need_sign_in("Google sign-in expired")
            return False
        except ApiError as exc:
            self._set("error", "Offline, retrying" if exc.transient else f"Google returned {exc.status}")
            return False
        if not me.get("sub"):
            self._need_sign_in("Account id missing; sign in again")
            return False
        me_user = f"users/{me['sub']}"
        email = (me.get("email") or "").lower()
        parked, self._parked_chat = self._parked_chat, None
        if parked is not None and parked.me == me_user:
            parked.c = client  # same account: carry on from where it stopped
            self.watcher = parked
        else:
            try:
                my_name = client.display_name(me_user)  # for "@First Last" typed without a mention tag
            except ApiError:
                my_name = None
            self.watcher = Watcher(client, self.cfg, me_user, my_name=my_name)
            self._held = []  # held alerts belong to the previous account
        # The Gmail window of this account only, unless config.json sets its own pattern.
        self._gmail_regex = (self.cfg["gmail_window_title_regex"]
                             or (re.escape(email) + r" - .*(Gmail|Mail)" if email else ""))
        granted = set(creds.scopes or [])
        factories = {
            "calendar": lambda: CalendarWatcher(CalendarClient(session), self.cfg),
            # Invite emails get the calendar banner instead of a second, email one, while the
            # calendar source runs (checked on each poll, so it follows the calendar on and off).
            "mail": lambda: MailWatcher(MailClient(session), self.cfg, email,
                                        skip_invites=lambda: self.calendar is not None
                                        and self.cfg["calendar_invites"]),
        }
        clients = {"calendar": CalendarClient, "mail": MailClient}
        for key, source in self.sources.items():
            old, old_account = source.parked
            source.parked = (None, "")
            source.stop()
            source.delay = source.next_at = 0.0
            if not self.cfg[source.config_key]:
                continue
            if source.scope not in granted or not email:
                source.stop(f"{source.name.capitalize()} alerts need one more sign-in", True)
                continue
            if old is not None and old_account == email:
                old.c = clients[key](session)  # keeps what it already alerted
                source.watcher = old
            else:
                source.watcher = factories[key]()
            source.account = email
        self._signed_out = False  # signed in again, also from Settings: a later expiry alerts
        if self._next_signin_notice:  # signed in again (Settings or the tray menu): no longer true
            self._next_signin_notice = 0.0  # a later expiry gets its own alert at once
            self._clear_group(SIGNIN_GROUP)
        self._set("starting", "Connected, reading spaces…")
        return True

    def _poll_source(self, source: _Source) -> PollResult:
        """Poll one optional source; its errors stay inside it."""
        watcher, now = source.watcher, time.time()
        if watcher is None or now < source.next_at:
            return PollResult()
        poll = float(self.cfg["poll_seconds"])
        try:
            result = watcher.poll()
        except ApiError as exc:
            if exc.refused:  # 401/403 that is not throttling: only this source stops, with a note
                log.error("%s alerts turned off: %s", source.name, exc)
                source.stop(f"{source.name.capitalize()} alerts off: Google returned {exc.status} (see log)",
                            needs_signin=exc.status == 403 and "scope" in exc.detail.lower())
                return PollResult()
            if not exc.transient:
                log.warning("%s poll failed, will retry: %s", source.name, exc)
            result = PollResult(error=exc)  # anything else: back off and try again
        except RefreshError:
            return PollResult()  # the Chat poll reports sign-in problems
        except Exception:
            log.exception("%s poll failed", source.name)  # once per back-off, not every poll
            result = PollResult(error=ApiError(500, "unexpected error"))
        if result.error is not None:  # throttled or offline: only this source waits
            source.delay = _backoff(source.delay or poll, result.error)
            source.next_at = now + source.delay
        else:
            source.delay = 0.0
        return result

    def _apply(self, result: PollResult) -> None:
        # Clear first, then show: a newer alert in the same group (a 1-minute meeting
        # reminder after the 10-minute one, a message after the space was read) must stay up.
        if result.cleared and self._held:  # read meanwhile: a held alert never shows
            cleared = set(result.cleared)
            self._held = [h for h in self._held if h[2].group not in cleared]
        for group in result.cleared:
            self._clear_group(group)
        # Chat or email read elsewhere: parked ones are marked read. A meeting ending or moving
        # clears its reminder too, but that is not reading it.
        read = [g for g in result.cleared if not g.startswith(CALENDAR_GROUP)]
        if read:
            self._mark_parked_read(read)
        self._deliver(self._hold_if_chat_in_front(result.alerts))

    def _hold_if_chat_in_front(self, alerts: list[Alert]) -> list[Alert]:
        """Hold Chat alerts back while the Chat window is in front (see HOLD_SECONDS)."""
        chat = [a for a in alerts if a.source == "chat"]
        if not chat or not self.cfg["skip_when_chat_focused"] \
                or not osutil.foreground_matches(self.cfg["chat_window_title_regex"]):
            return alerts
        now = time.time()
        self._held += [(now + HOLD_SECONDS, now, a) for a in chat]
        log.info("%d chat alert(s) held: the Chat window is active", len(chat))
        return [a for a in alerts if a.source != "chat"]

    def _poll_once(self, watcher: Watcher, delay: float) -> float:
        poll = float(self.cfg["poll_seconds"])
        chat_error: tuple[str, float] | None = None  # (status line, wait) when Chat failed
        try:
            result = watcher.poll()
        except RefreshError:
            self._need_sign_in("Google sign-in expired")
            return poll
        except ApiError as exc:
            if exc.status == 401:
                self._need_sign_in("Google sign-in expired")
                return poll
            result = PollResult()
            if exc.refused:
                log.error("Chat API refused access: %s", exc.detail)
                chat_error = ("Chat API access refused – see log", MAX_BACKOFF)
            elif exc.status == OFFLINE:
                log.info("offline: %s", exc.detail)
                chat_error = ("Offline, retrying", _backoff(delay, exc))
            else:
                log.warning("poll failed: %s", exc)
                chat_error = (f"Google returned {exc.status}, retrying", _backoff(delay, exc))

        if self.watcher is not watcher:  # signed out while this poll ran
            return poll
        self._apply(result)  # Chat first: it never waits for the email or calendar calls
        if chat_error is None:
            self._release_held(watcher)
        elif self._held:  # no read checks while Chat itself fails: try again after its back-off
            later = time.time() + chat_error[1]
            self._held = [(max(at, later), since, alert) for at, since, alert in self._held]
        # The other sources run even when Chat failed: a meeting reminder must not depend on it.
        for source in self.sources.values():
            extra = self._poll_source(source)
            if self.watcher is not watcher:
                return poll
            self._apply(extra)
        if chat_error is not None:
            self._set("error", chat_error[0])
            return chat_error[1]
        mail = self.mail  # read once (a source may have been turned off above)
        self.unread = watcher.unread_count + (mail.unread_count if mail else 0)
        extras = "".join(s.status for s in self.sources.values() if s.watcher is not None)
        self._set("ok", f"Watching {watcher.space_count} spaces{extras} · checked {time.strftime('%H:%M')}")
        return _backoff(delay, result.error) if result.error else poll

    def _release_held(self, watcher: Watcher) -> None:
        """Held Chat alerts whose wait is over: one read check per space; show the unread ones."""
        now = time.time()
        due_spaces = sorted({h[2].group for h in self._held if h[0] <= now})
        if not due_spaces:
            return
        if self._paused():  # paused: dropped like any new Chat alert, no need to ask Google
            self._held = [h for h in self._held if h[0] > now]
            return
        cleared, complete = watcher.check_read(due_spaces)
        if cleared:
            log.info("%d held chat space(s) dropped: read in Chat", len(cleared))
            self._apply(PollResult(cleared=cleared))  # drops their held alerts, updates the rest
        keep, show = [], []
        for at, since, alert in self._held:
            if at > now:
                keep.append((at, since, alert))
            elif complete or now - since >= HOLD_GIVE_UP_SECONDS:
                show.append(alert)
            else:  # Google unreachable: ask again after a normal poll interval, not every second
                keep.append((now + float(self.cfg["poll_seconds"]), since, alert))
        self._held = keep
        if show:
            log.info("%d held chat alert(s) shown: still unread", len(show))
            self._deliver(show)

    def _deliver(self, alerts: list[Alert]) -> None:
        if self._paused():
            # Pausing quiets Chat and email; a meeting reminder is time-bound and would be lost.
            alerts = [a for a in alerts if a.source == "calendar"]
        if not alerts or not (self.toaster or self.popups):
            return
        # No email banner while this account's Gmail is in front (its title names the account).
        if self.cfg["skip_when_chat_focused"] and any(a.source == "mail" for a in alerts) \
                and osutil.foreground_matches(self._gmail_regex):
            alerts = [a for a in alerts if a.source != "mail"]
            if not alerts:
                return
        # Banners stack and wait for you, so all of them are kept; Windows toasts are capped.
        shown = alerts if self.popups else alerts[-MAX_TOASTS_PER_POLL:]
        hidden = len(alerts) - len(shown)
        for alert in shown:
            self._toast(alert.title, alert.body, alert.url, alert.group, alert.message, alert.source,
                        alert.kind, alert.starts_at)
        if hidden:
            self._notice(f"{hidden} more new alert{'s' if hidden > 1 else ''}", "Open Google Chat to see them",
                         f"more-{time.time()}")

    def _notice(self, title: str, body: str, tag: str, group: str = "system", action=None) -> None:
        """The app's own notice (set-up, sign in, "N more"): its bell and name, never a Chat look.
        The banner's header already names the app, so the title says what is needed. A click on
        the banner runs action() when given (sign in, Settings), else opens Google Chat."""
        self._toast(title, body, launcher.CHAT_HOME, group, tag, "app", action=action)

    def _toast(self, title: str, body: str, url: str, group: str, tag: str, source: str,
               kind: str = "", starts_at: float = 0, action=None) -> None:
        # Top-right banner when enabled; the Windows toast then only files it silently in
        # the notification centre as history (also when the banner is held back while you
        # present). Without banners it is the normal Windows pop-up. kind picks the per-kind
        # banner settings; the app's own notices (sign-in, "N more") use the defaults.
        if self.popups:
            self.popups.show(title, body, url, group, source,
                             seconds=self.cfg["banner_seconds"].get(kind, 0),
                             while_presenting=self.cfg["show_while_presenting"].get(kind, False),
                             starts_at=starts_at, action=action)
        if not self.toaster:
            return
        popup = self.popups is None
        try:
            self.toaster.show(title, body, launcher.build_launch_uri(url), group, tag,
                              sound=bool(self.cfg["sound"]) and popup, popup=popup)
        except Exception as exc:
            log.error("toast failed: %s", exc)
