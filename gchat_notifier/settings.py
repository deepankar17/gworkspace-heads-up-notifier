"""Settings window: link your own Google Cloud OAuth client, sign in, and choose what alerts.

It runs as its own process (``--settings``), not inside the tray app: the banner thread there
keeps its windows from ever taking focus, and a form needs focus to be typed into. The tray
app notices the files this window writes (config.json, client_secret.json, token.bin) and
applies them; it also wakes as soon as this window closes.
"""

from __future__ import annotations

import copy
import json
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from . import __version__, auth, config, osutil, update
from .calendar_watch import CALENDAR_SCOPE
from .client_file import check_client_file, link_client_file, linked_client_id  # noqa: F401 (re-exported)
from .mail import GMAIL_SCOPE

log = logging.getLogger(__name__)

TITLE = f"{config.DISPLAY_NAME} – Settings"
PROJECT_URL = f"https://github.com/{update.REPO}"
SETUP_GUIDE_URL = f"{PROJECT_URL}#set-up-google-once-about-10-minutes"
# On/off settings shown as checkboxes; the form uses the config keys themselves.
BOOL_KEYS = ("mentions_include_direct_messages", "mentions_include_all", "notify_bots", "respect_space_settings",
             "skip_when_chat_focused", "email_alerts", "email_include_cc", "calendar_alerts", "calendar_invites",
             "sound", "check_for_updates")
LINK, MUTED, ERROR = "#0a64d8", "#6e6e73", "#b3261e"
MAC = config.MAC
HEADING_FONT = ("Helvetica Neue", 13, "bold") if MAC else ("Segoe UI Semibold", 10)


# ------------------------------------------------------------------ form <-> config

def form_values(cfg: dict) -> dict:
    """The settings as the window shows them: config keys for the checkboxes, text for the rest."""
    return {**{key: cfg[key] for key in BOOL_KEYS},
            "alert_on": cfg["alert_on"],
            "popup_position": cfg["popup_position"],
            "minutes": ", ".join(str(m) for m in cfg["calendar_reminder_minutes"]),
            "poll": str(int(cfg["poll_seconds"])),
            "nudge": str(int(cfg["nudge_minutes"])),
            **_kind_values(cfg)}


def _kind_values(cfg: dict) -> dict:
    """Per kind of alert: stays until I act / closes after N s, show text, show while presenting."""
    out = {}
    for kind in config.KINDS:
        seconds = int(cfg["banner_seconds"][kind])
        out[f"stay.{kind}"] = seconds == 0
        out[f"secs.{kind}"] = str(seconds or 10)
        out[f"text.{kind}"] = cfg["show_text"][kind]
        out[f"present.{kind}"] = cfg["show_while_presenting"][kind]
    return out


def _number(text: str, low: int, high: int, what: str) -> int:
    try:
        value = int(str(text).strip())
    except ValueError:
        raise ValueError(f"{what} must be a whole number.") from None
    if not low <= value <= high:
        raise ValueError(f"{what} must be between {low} and {high}.")
    return value


def apply_form(cfg: dict, form: dict) -> dict:
    """A new config with the form's choices. Raises ValueError with a message for the user."""
    out = copy.deepcopy(cfg)
    out.update({key: bool(form[key]) for key in BOOL_KEYS})
    out["alert_on"], out["popup_position"] = form["alert_on"], form["popup_position"]
    parts = [p for p in str(form["minutes"]).replace(";", ",").split(",") if p.strip()]
    if not parts:
        raise ValueError("Give at least one reminder time, for example 10, 1.")
    out["calendar_reminder_minutes"] = [_number(p, 1, 1440, "Each reminder time (minutes)") for p in parts]
    out["banner_seconds"] = {
        k: 0 if form[f"stay.{k}"] else _number(form[f"secs.{k}"], 1, config.BANNER_SECONDS_MAX,
                                               f"{config.KIND_LABELS[k]}: close after (seconds)")
        for k in config.KINDS}
    out["show_text"] = {k: bool(form[f"text.{k}"]) for k in config.KINDS}
    out["show_while_presenting"] = {k: bool(form[f"present.{k}"]) for k in config.KINDS}
    out["poll_seconds"] = _number(form["poll"], config.MINIMUM["poll_seconds"], 300, "Check every (seconds)")
    out["nudge_minutes"] = _number(form["nudge"], 0, 120, "Nudge a banner I leave alone every (minutes)")
    return config._validate(out)  # sorts the minutes, guards the choices


def save_config(cfg: dict) -> None:
    config.save_user(cfg)


def account_text(client_linked: bool, creds, email: str | None = None) -> str:
    if not client_linked:
        return "Link the client file first."
    if creds is None:
        return "Not signed in."
    granted = set(creds.scopes or [])
    extras = "  ".join(f"{name} {'✓' if scope in granted else '✗ (not granted)'}"
                       for name, scope in (("Gmail", GMAIL_SCOPE), ("Calendar", CALENDAR_SCOPE)))
    return f"Signed in{' as ' + email if email else ''}. Chat ✓  {extras}"


def update_offer(release: update.Release | None, error: str | None, installable: bool) -> tuple[str, str, str]:
    """After a check: what the About tab says, its button's text, and what the button does next
    ("check" again, "install" in one click, or "download" from the release page)."""
    if release is None:
        return f"Could not check for updates: {error}.", "Try again", "check"
    if not update.is_newer(release.version):
        return "You have the latest version.", "Check again", "check"
    if installable:
        return (f"Version {release.version} is available. Updating closes this window and restarts the "
                "app; your settings and sign-in stay.", f"Update to version {release.version}", "install")
    return f"Version {release.version} is available.", f"Download version {release.version}", "download"


# ------------------------------------------------------------------ window

def _opens(widget, url: str) -> None:
    """A click on widget opens url in the browser (a later call replaces the page)."""
    widget.bind("<Button-1>", lambda _e: osutil.open_in_browser(url))


class SettingsWindow:
    def __init__(self, root, cfg: dict, about: bool = False):
        self.root, self.cfg = root, cfg
        root.title(TITLE)
        root.resizable(False, False)
        self.vars = {key: tk.BooleanVar(value=value) if isinstance(value, bool) else tk.StringVar(value=value)
                     for key, value in form_values(cfg).items()}
        for key in ("alert_on", "email_alerts", "calendar_alerts", "popup_position",  # what enables other options
                    *(f"stay.{k}" for k in config.KINDS)):
            self.vars[key].trace_add("write", lambda *_: self._sync())
        self._groups: dict[str, list] = {}
        self._emails: dict[str, str] = {}  # refresh token -> account email, fetched once
        self._from_workers: queue.SimpleQueue = queue.SimpleQueue()  # see _later()

        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        self._account(tabs)
        self._alerts(tabs)
        self._banners(tabs)
        self._about(tabs)
        self.tabs = tabs
        tabs.bind("<<NotebookTabChanged>>", self._about_shown)  # unbound by the first check
        if about:
            tabs.select(self.about_tab)

        bar = ttk.Frame(root)
        bar.pack(fill="x", padx=12, pady=(0, 12))
        self.message = ttk.Label(bar, text="", foreground=ERROR, wraplength=330)
        self.message.pack(side="left")
        ttk.Button(bar, text="Cancel", command=root.destroy).pack(side="right")
        ttk.Button(bar, text="Save", command=self.save, default="active").pack(side="right", padx=(0, 6))
        root.bind("<Return>", lambda _e: self.save())
        root.bind("<Escape>", lambda _e: root.destroy())
        self._sync()
        root.after_idle(self.refresh_account)  # paint first; reading the token takes a moment
        self._run_later()

    # ---------------------------------------------------------------- layout helpers

    @staticmethod
    def _tab(tabs, title: str):
        frame = ttk.Frame(tabs, padding=14)
        tabs.add(frame, text=title)
        return frame

    @staticmethod
    def _heading(parent, text: str, first: bool = False):
        ttk.Label(parent, text=text, font=HEADING_FONT).pack(anchor="w", pady=(0 if first else 12, 4))

    @staticmethod
    def _link(parent, text: str = "", url: str = ""):
        link = ttk.Label(parent, text=text, foreground=LINK, cursor="hand2")
        if url:
            _opens(link, url)
        return link

    def _check(self, parent, key: str, text: str, indent: int = 0, group: str | None = None):
        box = ttk.Checkbutton(parent, text=text, variable=self.vars[key])
        box.pack(anchor="w", padx=(indent, 0), pady=1)
        if group:
            self._groups.setdefault(group, []).append(box)

    def _radio(self, parent, key: str, value: str, text: str):
        ttk.Radiobutton(parent, text=text, value=value, variable=self.vars[key]).pack(anchor="w", pady=1)

    def _entry_row(self, parent, key: str, before: str, after: str, width: int, indent: int = 0,
                   group: str | None = None):
        row = ttk.Frame(parent)
        row.pack(anchor="w", padx=(indent, 0), pady=2)
        widgets = [ttk.Label(row, text=before), ttk.Entry(row, textvariable=self.vars[key], width=width),
                   ttk.Label(row, text=after)]
        for w in widgets:
            w.pack(side="left", padx=(0, 4))
        if group:
            self._groups.setdefault(group, []).extend(widgets)

    # ---------------------------------------------------------------- tabs

    def _account(self, tabs):
        tab = self._tab(tabs, "Google account")
        self._heading(tab, "1. Link your Google Cloud OAuth client", first=True)
        ttk.Label(tab, wraplength=470, justify="left", text=(
            "The notifier reads Chat, Gmail and Calendar through your own Google Cloud project. "
            "Create a Desktop app OAuth client there (about 10 minutes, once), download its JSON "
            "file and choose it here.")).pack(anchor="w")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=(8, 0))
        self.client_label = ttk.Label(row, text="")
        self.client_label.pack(side="left")
        ttk.Button(row, text="Choose client file…", command=self.choose_client).pack(side="right")
        self._link(tab, "How to create it (set-up guide)", SETUP_GUIDE_URL).pack(anchor="w", pady=(6, 0))

        self._heading(tab, "2. Sign in")
        self.signin_label = ttk.Label(tab, text="", wraplength=470, justify="left")
        self.signin_label.pack(anchor="w")
        buttons = ttk.Frame(tab)
        buttons.pack(anchor="w", pady=(8, 0))
        self.signin_button = ttk.Button(buttons, text="Sign in with Google", command=self.sign_in)
        self.signin_button.pack(side="left")
        self.signout_button = ttk.Button(buttons, text="Sign out", command=self.sign_out)
        self.signout_button.pack(side="left", padx=(6, 0))
        ttk.Label(tab, wraplength=470, justify="left", foreground=MUTED, text=(
            "Sign-in opens in your browser (the Chrome profile of your Google Chat app when there "
            f"is one). {auth.vault.WHERE}")).pack(anchor="w", pady=(10, 0))

    def _alerts(self, tabs):
        tab = self._tab(tabs, "Alerts")
        self._heading(tab, "Google Chat", first=True)
        self._radio(tab, "alert_on", "all", "Every new message")
        self._radio(tab, "alert_on", "mentions", "Only messages for me: @mentions of me, plus…")
        self._check(tab, "mentions_include_direct_messages", "direct messages", indent=22, group="mentions")
        self._check(tab, "mentions_include_all", "@all in a space", indent=22, group="mentions")
        self._check(tab, "respect_space_settings", "Follow each space's own mute / notification setting")
        self._check(tab, "notify_bots", "Include messages from bots (Jira, Jenkins…)")
        self._check(tab, "skip_when_chat_focused",
                    "While the Chat window is open, wait 15 s and alert only if still unread")
        self._heading(tab, "Gmail")
        self._check(tab, "email_alerts", "New unread Inbox mail with me in the To line")
        self._check(tab, "email_include_cc", "also when I am only in CC", indent=22, group="email")
        self._heading(tab, "Google Calendar")
        self._check(tab, "calendar_alerts", "Meeting reminders")
        self._entry_row(tab, "minutes", "Remind me", "minutes before (e.g. 10, 1)", 10, 22, "calendar")
        self._check(tab, "calendar_invites", "A banner when a new invite arrives", indent=22, group="calendar")

    def _banners(self, tabs):
        tab = self._tab(tabs, "Banners & sound")
        if not MAC:  # macOS has only the banners
            self._heading(tab, "Style", first=True)
            self._radio(tab, "popup_position", "top-right", "Banners in the top-right corner (stack, never take focus)")
            self._radio(tab, "popup_position", "windows", "Standard Windows notifications (bottom right)")
        self._heading(tab, "Each kind of alert", first=MAC)
        grid = ttk.Frame(tab)
        grid.pack(anchor="w", fill="x")
        for col, text in enumerate(("", "Stays until\nI act", "or closes\nafter (s)", "Shows\ntext",
                                    "Shows while\npresenting")):
            ttk.Label(grid, text=text, foreground=MUTED, justify="center").grid(row=0, column=col, padx=6, pady=(0, 4))
        for row, kind in enumerate(config.KINDS, start=1):
            ttk.Label(grid, text=config.KIND_LABELS[kind]).grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
            stay = ttk.Checkbutton(grid, variable=self.vars[f"stay.{kind}"])
            stay.grid(row=row, column=1)
            seconds = ttk.Entry(grid, textvariable=self.vars[f"secs.{kind}"], width=5)
            seconds.grid(row=row, column=2)
            self._groups.setdefault(f"close.{kind}", []).append(seconds)
            ttk.Checkbutton(grid, variable=self.vars[f"text.{kind}"]).grid(row=row, column=3)
            present = ttk.Checkbutton(grid, variable=self.vars[f"present.{kind}"])
            present.grid(row=row, column=4)
            self._groups.setdefault("banners", []).extend([stay, present])  # our banners only
        ttk.Label(tab, foreground=MUTED, wraplength=470, justify="left", text=(
            "Text: message text, email subject and preview, meeting name; turn it off for shared "
            "screens. Presenting: also while you present, share your screen or run a full-screen "
            "app.")).pack(anchor="w", pady=(6, 0))
        self._heading(tab, "Other")
        self._check(tab, "sound", "Play a sound")
        self._entry_row(tab, "nudge", "Nudge a banner I leave alone every", "minutes (0: never)", 4,
                        group="banners")
        self._check(tab, "check_for_updates", "Tell me when a new version is out (checked once a day)")
        self._entry_row(tab, "poll", "Check for new messages every", "seconds", 5)

    def _about(self, tabs):
        tab = self.about_tab = self._tab(tabs, "About")
        self._heading(tab, config.DISPLAY_NAME, first=True)
        ttk.Label(tab, text=f"Version {__version__}").pack(anchor="w")
        self._link(tab, "What's new in this version", update.release_page(__version__)).pack(anchor="w", pady=(6, 0))
        self._link(tab, "Help and source code on GitHub", PROJECT_URL).pack(anchor="w", pady=(2, 0))
        self._heading(tab, "Updates")
        self.update_label = ttk.Label(tab, wraplength=470, justify="left", text=(
            "Look for a newer version on GitHub." if not self.cfg["check_for_updates"] else ""))
        self.update_label.pack(anchor="w")
        self.news_link = self._link(tab)  # the newer release, once one is found
        self.update_button = ttk.Button(tab, text="Check for updates", command=self.check_for_update)
        self.update_button.pack(anchor="w", pady=(8, 0))

    def _sync(self) -> None:
        """Enable the options that apply to the current choices."""
        v = self.vars
        on = {"mentions": v["alert_on"].get() == "mentions", "email": v["email_alerts"].get(),
              "calendar": v["calendar_alerts"].get(),
              "banners": v["popup_position"].get() == "top-right",
              **{f"close.{k}": v["popup_position"].get() == "top-right" and not v[f"stay.{k}"].get()
                 for k in config.KINDS}}
        for group, widgets in self._groups.items():
            for w in widgets:
                w.state(["!disabled"] if on[group] else ["disabled"])

    # ---------------------------------------------------------------- actions

    def refresh_account(self) -> None:
        client = linked_client_id()
        self.client_label.configure(text=f"Linked: …{client[-40:]}" if client else "No client file linked yet")
        creds = auth.load_credentials()
        key = creds.refresh_token if creds else None
        self.signin_label.configure(text=account_text(bool(client), creds, self._emails.get(key)))
        if creds is not None and key not in self._emails:
            threading.Thread(target=self._fetch_email, args=(creds, bool(client)), daemon=True).start()
        self.signin_button.state(["!disabled"] if client else ["disabled"])
        self.signout_button.state(["!disabled"] if creds else ["disabled"])

    def _fetch_email(self, creds, client_linked: bool) -> None:
        try:
            from google.auth.transport.requests import AuthorizedSession

            from .chat_client import ChatClient
            email = ChatClient(AuthorizedSession(creds)).whoami().get("email")
        except Exception:  # offline or token revoked: the plain status is enough
            return
        if email:
            self._emails[creds.refresh_token] = email
            self._later(lambda: self.signin_label.configure(text=account_text(client_linked, creds, email)))

    def choose_client(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title="Choose the OAuth client file",
                                          filetypes=[("OAuth client file", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            link_client_file(Path(path))
        except (OSError, ValueError) as exc:
            self.message.configure(text=str(exc))
            return
        self.message.configure(text="")
        self.refresh_account()

    def _later(self, fn) -> None:
        """From a worker thread: run fn on the Tk thread. Tk itself is never touched from another
        thread; the Tk thread picks fn up within 100 ms (nothing happens if the window has closed)."""
        self._from_workers.put(fn)

    def _run_later(self) -> None:
        while True:
            try:
                fn = self._from_workers.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:  # one bad step must not stop the window hearing from the others
                log.exception("settings window step failed")
        self._show_about_if_asked()
        self.root.after(100, self._run_later)

    def _show_about_if_asked(self) -> None:
        """The tray's About… while this window is open (another process): switch to About."""
        try:
            config.SHOW_ABOUT_FILE.unlink()
        except OSError:  # not asked (or in use for a moment: the next round takes it)
            return
        self.tabs.select(self.about_tab)  # like a click: checks for updates if that is on

    def _about_shown(self, _event=None) -> None:
        if self.cfg["check_for_updates"] and self.tabs.select() == str(self.about_tab):
            self.check_for_update()

    def _busy(self, text: str) -> None:
        """The About tab is checking or downloading: say what, and the button waits."""
        self.update_label.configure(text=text, foreground="")
        self.news_link.pack_forget()
        self.update_button.state(["disabled"])

    def _show_update(self, text: str, button: str, command, colour: str, news: update.Release | None) -> None:
        """The About tab after a check or a failed update: what it found, and what the button does next."""
        self.update_label.configure(text=text, foreground=colour)
        if news is None:
            self.news_link.pack_forget()
        else:
            _opens(self.news_link, news.page)
            self.news_link.configure(text=f"What's new in version {news.version}")
            self.news_link.pack(anchor="w", pady=(4, 0), before=self.update_button)
        self.update_button.configure(text=button, command=command)
        self.update_button.state(["!disabled"])

    def check_for_update(self) -> None:
        self.tabs.unbind("<<NotebookTabChanged>>")  # checked once: showing the tab again does not ask again
        self._busy("Asking GitHub for the newest version…")

        def run():
            try:
                release, error = update.latest(), None
                installable = update.can_install(release)
            except update.UpdateError as exc:
                release, error, installable = None, str(exc), False
            except Exception as exc:  # anything unforeseen: never leave "Asking GitHub…" up for good
                log.exception("update check failed")
                release, error, installable = None, f"something went wrong ({exc.__class__.__name__})", False
            self._later(lambda: self._offer(release, error, installable))

        threading.Thread(target=run, name="update-check", daemon=True).start()

    def _offer(self, release, error, installable: bool) -> None:
        text, button, action = update_offer(release, error, installable)
        command = {"check": self.check_for_update,
                   "install": lambda: self.install_update(release),
                   "download": lambda: osutil.open_in_browser(release.page)}[action]
        self._show_update(text, button, command, ERROR if release is None else "",
                          news=release if action == "install" else None)

    def install_update(self, release: update.Release) -> None:
        """One click: download, check and start the installer. It closes this window and the tray
        app, updates, and starts the new version; a failure is said here."""
        self._busy(f"Downloading version {release.version}. This window closes and the app "
                   "restarts by itself in a minute.")

        def run():
            try:
                update.install_release(release)
            except update.UpdateError as exc:
                log.warning("update to %s failed: %s", release.version, exc)
                reason = f"{exc}."  # exc itself is gone once this block ends
                self._later(lambda: self._show_update(reason, "Try again", lambda: self.install_update(release),
                                                      ERROR, news=release))
            else:
                log.info("installer for version %s started", release.version)

        threading.Thread(target=run, name="update", daemon=True).start()

    def _in_background(self, work, name: str) -> None:
        """Run a network step off the Tk thread; show its error (if any) and refresh after."""
        def run():
            try:
                work()
                error = ""
            except auth.SignInError as exc:
                error = str(exc)
            self._later(lambda: (self.message.configure(text=error), self.refresh_account()))

        threading.Thread(target=run, name=name, daemon=True).start()

    def sign_in(self) -> None:
        self.signin_button.state(["disabled"])
        self.signin_label.configure(text="Waiting for you to finish signing in in your browser…")
        self._in_background(lambda: auth.sign_in(self.cfg), "sign-in")

    def sign_out(self) -> None:
        self.signout_button.state(["disabled"])
        self._in_background(auth.sign_out, "sign-out")  # revoking at Google is a network call

    def save(self) -> None:
        try:
            self.cfg = apply_form(self.cfg, {k: v.get() for k, v in self.vars.items()})
        except ValueError as exc:
            self.message.configure(text=str(exc))
            return
        save_config(self.cfg)
        log.info("settings saved")
        self.root.destroy()


def run_window(name: str, title: str, build, tell_open=None) -> int:
    """Run one of the app's own windows (its own process): one copy at a time (a second start
    brings the first forward, after tell_open() if given), the bell as its icon. build(root) fills
    the Tk root."""
    from PIL import ImageTk

    from .icons import app_icon

    instance = osutil.acquire_single_instance(name)
    if instance is None:  # already open: bring it forward
        if tell_open:
            tell_open()
        osutil.focus_existing(name, title)
        return 0
    root = tk.Tk()
    bell = ImageTk.PhotoImage(app_icon(64), master=root)
    root.iconphoto(True, bell)  # the bell in the title bar and taskbar
    build(root)
    osutil.bring_to_front()  # macOS: the menu bar app has no Dock icon until a window opens
    root.lift()
    root.focus_force()
    root.mainloop()
    return 0


def run(cfg: dict, about: bool = False) -> int:
    """about: open at the About tab (if Settings is open already, it comes forward at About)."""
    return run_window("Local\\gchat-notifier-settings", TITLE, lambda root: SettingsWindow(root, cfg, about),
                      tell_open=_ask_open_window_for_about if about else None)


def _ask_open_window_for_about() -> None:
    try:
        config.SHOW_ABOUT_FILE.touch()  # APP_DIR exists: the open window's process made it
    except OSError as exc:  # it still comes forward, at the tab it shows
        log.warning("could not ask the open Settings window for About: %s", exc)
