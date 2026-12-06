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
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, ttk

from . import auth, config
from .calendar_watch import CALENDAR_SCOPE
from .client_file import check_client_file, link_client_file, linked_client_id  # noqa: F401 (re-exported)
from .mail import GMAIL_SCOPE

log = logging.getLogger(__name__)

TITLE = f"{config.DISPLAY_NAME} – Settings"
SETUP_GUIDE_URL = "https://github.com/deepankar17/gworkspace-heads-up-notifier#set-up-google-once-about-10-minutes"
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


# ------------------------------------------------------------------ window

class SettingsWindow:
    def __init__(self, root, cfg: dict):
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

        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        self._account(tabs)
        self._alerts(tabs)
        self._banners(tabs)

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

    # ---------------------------------------------------------------- layout helpers

    @staticmethod
    def _tab(tabs, title: str):
        frame = ttk.Frame(tabs, padding=14)
        tabs.add(frame, text=title)
        return frame

    @staticmethod
    def _heading(parent, text: str, first: bool = False):
        ttk.Label(parent, text=text, font=HEADING_FONT).pack(anchor="w", pady=(0 if first else 12, 4))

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
        guide = ttk.Label(tab, text="How to create it (set-up guide)", foreground=LINK, cursor="hand2")
        guide.pack(anchor="w", pady=(6, 0))
        guide.bind("<Button-1>", lambda _e: webbrowser.open(SETUP_GUIDE_URL))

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
            self.root.after(0, lambda: self.signin_label.configure(text=account_text(client_linked, creds, email)))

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

    def _in_background(self, work, name: str) -> None:
        """Run a network step off the Tk thread; show its error (if any) and refresh after."""
        def run():
            try:
                work()
                error = ""
            except auth.SignInError as exc:
                error = str(exc)
            self.root.after(0, lambda: (self.message.configure(text=error), self.refresh_account()))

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


def run_window(name: str, title: str, build) -> int:
    """Run one of the app's own windows (its own process): one copy at a time (a second start
    brings the first forward), the bell as its icon. build(root) fills the Tk root."""
    from PIL import ImageTk

    from . import osutil
    from .icons import app_icon

    instance = osutil.acquire_single_instance(name)
    if instance is None:  # already open: bring it forward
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


def run(cfg: dict) -> int:
    return run_window("Local\\gchat-notifier-settings", TITLE, lambda root: SettingsWindow(root, cfg))
