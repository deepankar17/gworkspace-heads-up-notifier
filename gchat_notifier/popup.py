"""macOS-style banners in the top-right corner of the primary screen.

Windows toasts always appear bottom-right and apps cannot move them, so these banners
are our own borderless Tk windows:

* they stay until you act: click opens the conversation, the cross dismisses
  (or, per kind of alert, close on their own after some seconds);
* up to MAX_VISIBLE show at once, newest on top; older ones wait behind a
  "+N more / Clear all" bar and move up as you clear the ones in front;
* reading a conversation in Chat closes its banners (clear_group);
* a banner you leave alone gets a nudge every few minutes (Settings): it shakes once and
  its border turns orange, until you act on it;
* Snooze puts a banner away for 5 min, 15 min or 1 hour; it comes back with the sound
  unless it was cleared meanwhile (message read, meeting reminder replaced or over);
* they never take keyboard focus and follow the Windows light/dark setting;
* while you present or run a full-screen app they wait (unless that kind may show then)
  and appear once you stop, unless cleared meanwhile.

The stack logic here is shared with macOS: popup_mac.py draws the same banners as AppKit
panels and plugs in through the hooks marked "window system" below.
"""

from __future__ import annotations

import functools
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .config import DISPLAY_NAME
from .osutil import MAC, dark_mode, play_alert_sound, quiet_now, work_area
from .watcher import clip, meeting_lead

log = logging.getLogger(__name__)

MAX_VISIBLE = 4
MAX_WAITING = 200  # oldest dropped beyond this (e.g. after a long sleep)
BASE_W, BASE_H, BASE_GAP, BASE_MARGIN, BASE_BAR_H = 360, 84, 10, 14, 34
IDLE_TICK_MS, BUSY_TICK_MS = 500, 100
SNOOZE_CHOICES = (("5 min", 5), ("15 min", 15), ("1 hour", 60))  # (link text, minutes)
SNOOZE_FONT = ("Segoe UI Semibold", 8)
NUDGE_COLOUR = "#ff8a00"  # the border of a banner you have left alone
SHAKE = (8, -8, 6, -6, 3, -3, 0)  # one nudge: sideways offsets in design pixels, SHAKE_STEP_MS apart
SHAKE_STEP_MS = 35

if not MAC:  # the Tk + Win32 window system; macOS: popup_mac.py
    import ctypes
    from ctypes import wintypes

    from .winutil import foreground_window, user32 as _user32, window_thread

    _user32.GetParent.argtypes = [wintypes.HWND]
    _user32.GetParent.restype = wintypes.HWND
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _user32.SetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _HWND_TOPMOST = wintypes.HWND(-1)

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST, _WS_EX_TOOLWINDOW, _WS_EX_NOACTIVATE = 0x8, 0x80, 0x08000000
_SW_SHOWNOACTIVATE = 4
_SWP_NOSIZE, _SWP_NOACTIVATE = 0x1, 0x10


@dataclass(frozen=True)
class Banner:
    title: str
    body: str
    url: str
    group: str = ""  # Chat space or one email; reading it elsewhere closes its banners
    source: str = "chat"  # "chat" | "mail" | "calendar": header label and icon
    at: float = field(default_factory=time.time, compare=False)  # when it arrived: the header time
    seconds: float = 0  # 0: stays until you act; else closes itself after this many seconds
    while_presenting: bool = False  # shown even while you present / share the screen
    starts_at: float = 0  # meeting reminders: start time, so the title is right when it shows late
    # The app's own notices: what a click does instead of opening url (sign in again, Settings).
    action: Callable[[], None] | None = field(default=None, compare=False)


# ------------------------------------------------------------------ helpers

def focus_action(fg, fg_thread: int, banner_thread: int, last_foreign, fg_visible: bool = True):
    """What the focus guard does with the current foreground window:
    ("remember", fg) while a visible window of another thread is active, ("return",
    last_foreign) when one of the banner thread's windows took focus, else None.
    Only the banner thread's windows count: the tray menu lives in another thread of this
    process and must keep the focus Windows gives it. Hidden windows (such as the tray's
    message window while its menu is open) are never remembered: giving focus back to one
    would swallow the user's typing."""
    if not fg:
        return None
    if fg_thread != banner_thread:
        return ("remember", fg) if fg_visible else None
    return ("return", last_foreign) if last_foreign else None


def plan_stack(incoming: list, visible: list, waiting: list,
               max_visible: int = MAX_VISIBLE, max_waiting: int = MAX_WAITING):
    """New arrivals (oldest first) join the stack, newest on top.
    Returns (new_on_top, keep_count, waiting): the arrivals to build windows for (newest
    first), how many of the current visible banners stay, and the new waiting list
    (newest first, capped). Only the visible slots ever get a window."""
    newest_first = list(reversed(incoming))
    new_on_top = newest_first[:max_visible]
    keep = max(0, max_visible - len(new_on_top))
    waiting = newest_first[max_visible:] + list(visible[keep:]) + list(waiting)
    return new_on_top, min(keep, len(visible)), waiting[:max_waiting]


class SnoozeList:
    """Banners put away with Snooze and the wall-clock time (time.time()) each comes back.
    Wall clock, not monotonic: "back in 1 hour" means an hour on the clock, sleep included."""

    def __init__(self) -> None:
        self._items: list[tuple[float, Banner]] = []

    def __len__(self) -> int:
        return len(self._items)

    def add(self, banner: Banner, until: float) -> None:
        self._items.append((until, banner))

    def drop(self, match) -> None:
        """Forget snoozed banners that were cleared meanwhile (read elsewhere, replaced, over)."""
        self._items = [(t, b) for t, b in self._items if not match(b)]

    def pop_due(self, now: float) -> list[Banner]:
        """The banners whose time has come, earliest first."""
        due, later = [], []
        for item in self._items:
            (due if item[0] <= now else later).append(item)
        self._items = later
        return [banner for _, banner in sorted(due, key=lambda item: item[0])]


def with_current_lead(banner: Banner, now: float) -> Banner:
    """A meeting reminder shown late (snoozed, held while you presented) says how far off the
    meeting is now, not when the alert came: "Started 5 min ago" instead of "In 10 min"."""
    if not banner.starts_at or ": " not in banner.title:
        return banner
    rest = banner.title.split(": ", 1)[1]
    return replace(banner, title=clip(f"{meeting_lead(banner.starts_at, now)}: {rest}", 120))


def split_held(banners: list[Banner], must_wait) -> tuple[list[Banner], list[Banner]]:
    """(show now, keep waiting), both in the given order (oldest first). Banners that may not
    show yet (presenting, alerts paused) wait and are asked again next tick; beyond
    MAX_WAITING the oldest waiting ones are dropped."""
    show, wait = [], []
    for banner in banners:
        (wait if must_wait(banner) else show).append(banner)
    return show, wait[-MAX_WAITING:]


def _no_activate(hwnd) -> None:
    style = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    _user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW | _WS_EX_TOPMOST)


def stack_positions(area: tuple[int, int, int, int], heights: list[int], width: int,
                    margin: int, gap: int) -> list[tuple[int, int]]:
    """Top-right stack, first item at the top."""
    _, top, right, _ = area
    x = right - width - margin
    y = top + margin
    out = []
    for h in heights:
        out.append((x, y))
        y += h + gap
    return out


def banner_label(banner: Banner) -> str:
    """Small header above the title: which app the alert is from ("app": this app's own notices)."""
    return {"mail": "GMAIL", "calendar": "GOOGLE CALENDAR", "app": DISPLAY_NAME.upper()}.get(banner.source,
                                                                                             "GOOGLE CHAT")


def _palette(dark: bool) -> dict:
    if dark:
        return {"bg": "#2c2c2e", "border": "#3d3d40", "title": "#f5f5f7", "body": "#d1d1d6",
                "meta": "#98989d", "link": "#64a8ff"}
    return {"bg": "#f6f6f6", "border": "#dcdcdc", "title": "#1c1c1e", "body": "#3a3a3c",
            "meta": "#6e6e73", "link": "#0a64d8"}


# ------------------------------------------------------------------ manager

class PopupManager:
    """Owns a Tk thread; show() and clear_group() may be called from any thread."""

    def __init__(self, on_click, sound: bool = True, icon_images: dict | None = None, hold=None, on_park=None,
                 nudge_minutes: float = 0):
        self._on_click = on_click
        self._on_park = on_park  # on_park(banner): keep it in the Parked list; None: no Park link
        # hold(banner): True while a banner must wait (alerts paused); asked in the Tk thread
        self._hold = hold or (lambda banner: False)
        self.configure(sound, nudge_minutes)
        # PIL image per alert source ("chat", "mail", "calendar"), made into Tk photos in the Tk thread
        self._icon_images = dict(icon_images or {})
        self._queue: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._cards: list[_Card] = []  # visible, newest first
        self._waiting: list[Banner] = []  # not shown yet, newest first
        self._snoozed = SnoozeList()  # Tk thread only
        self._held: list[Banner] = []  # may not show yet (presenting, alerts paused), oldest first; Tk thread
        self._bar: _MoreBar | None = None
        self.failed = False
        self.scale = 1.0  # screen pixels per design pixel, set by the window system
        self._start()

    # -------------------------------------------------------------- window system (Tk + Win32)
    # popup_mac.MacPopupManager replaces these with AppKit ones.

    def _start(self) -> None:
        """Start the window system; self.failed when banners cannot work."""
        self._thread_id = 0  # native id of the Tk thread, set when it starts
        fg = foreground_window()  # the user's window before any banner
        self._last_foreign = fg if fg and _user32.IsWindowVisible(fg) else None
        threading.Thread(target=self._run, name="popups", daemon=True).start()
        self._ready.wait(5)

    def _after(self, ms: int, fn):
        """Run fn in the banner thread after ms milliseconds."""
        return self.root.after(ms, fn)

    def _card(self, banner: Banner) -> "_Card":
        return _Card(self, banner)

    def _more_bar(self) -> "_MoreBar":
        return _MoreBar(self)

    def guard_focus(self) -> None:
        """Remember the user's window; if a banner window took focus, hand it straight back."""
        fg = foreground_window()
        action = focus_action(fg, window_thread(fg), self._thread_id, self._last_foreign,
                              bool(fg) and bool(_user32.IsWindowVisible(fg)))
        if action is None:
            return
        kind, hwnd = action
        if kind == "remember":
            self._last_foreign = hwnd
        elif _user32.IsWindow(hwnd):
            _user32.SetForegroundWindow(hwnd)
            log.debug("focus returned to the user's window")

    # -------------------------------------------------------------- public (any thread)

    def show(self, title: str, body: str, url: str, group: str = "", source: str = "chat",
             seconds: float = 0, while_presenting: bool = False, starts_at: float = 0,
             action: Callable[[], None] | None = None) -> bool:
        """Queue a banner. False if banners are broken. seconds > 0: it closes itself after that
        long. While you present it waits for you to stop, unless while_presenting."""
        if self.failed:
            return False
        self._queue.put(("show", Banner(title, body, url, group, source, seconds=seconds,
                                        while_presenting=while_presenting, starts_at=starts_at,
                                        action=action)))
        return True

    def configure(self, sound: bool, nudge_minutes: float) -> None:
        """From Settings: sound on or off; nudge a banner left alone every N minutes (0: never)."""
        self._sound = sound
        self._nudge_every = max(0.0, float(nudge_minutes)) * 60

    def clear_group(self, group: str) -> None:
        if not self.failed and group:
            self._queue.put(("clear", group))

    def clear_all(self) -> None:
        """Every banner: on screen, waiting behind "+N more", snoozed and held back."""
        if not self.failed:
            self._queue.put(("clear_all", None))

    def set_icons(self, icon_images: dict) -> None:
        """New icons per source (Google's arrived): used by banners from now on."""
        if not self.failed:
            self._queue.put(("icons", icon_images))

    @property
    def count(self) -> int:
        return len(self._cards) + len(self._waiting)

    # -------------------------------------------------------------- Tk thread

    def _run(self) -> None:
        try:
            import tkinter as tk
            from PIL import ImageTk

            self._tk = tk
            self._thread_id = threading.get_native_id()  # == the Win32 thread id of our windows
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.update_idletasks()
            # Tk can activate its hidden root window when banners come and go; that would
            # swallow the user's typing, so it may never be activated.
            _no_activate(_user32.GetParent(self.root.winfo_id()) or self.root.winfo_id())
            self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
            self._retired_photos: list = []  # replaced icons: banners on screen still show them
            self._photos = {}
            self._set_photos(self._icon_images)
            self._palette = _palette(dark_mode())
        except Exception:
            log.exception("popup window system unavailable")
            self.failed = True
            self._ready.set()
            return
        self._ready.set()
        self.guard_focus()
        self.root.after(100, self._drain)
        self.root.mainloop()

    def _set_photos(self, icon_images: dict) -> None:
        """Tk thread: PIL icons -> Tk photos. Replaced photos are kept alive (a Tk image deleted
        while a banner shows it would go blank)."""
        from PIL import ImageTk

        size = int(36 * self.scale)
        self._retired_photos += self._photos.values()
        self._photos = {source: ImageTk.PhotoImage(image.resize((size, size)), master=self.root)
                        for source, image in icon_images.items() if image is not None}

    def _drain(self) -> None:
        self.guard_focus()
        arrivals: list[Banner] = []
        try:
            while True:
                action, arg = self._queue.get_nowait()
                if action == "show":
                    arrivals.append(arg)
                    continue
                # A clear also covers the shows queued before it: they join the held list,
                # which it clears too, and the rest show below with the other arrivals.
                self._held += arrivals
                arrivals = []
                if action == "clear":
                    self._clear(lambda b: b.group == arg)
                elif action == "clear_all":
                    self._clear(lambda b: True)
                elif action == "icons":
                    self._set_photos(arg)
        except queue.Empty:
            pass
        except Exception:
            log.exception("banner update failed")
        # Oldest first: what already waited, snoozes now due, then the new arrivals.
        candidates, before = self._held + self._snoozed.pop_due(time.time()) + arrivals, len(self._held)
        presenting = functools.cache(quiet_now)  # asked at most once a tick, only when needed

        def must_wait(b: Banner) -> bool:
            return self._hold(b) or (not b.while_presenting and presenting())

        try:
            arrivals, self._held = split_held(candidates, must_wait)
        except Exception:  # a failing check never costs banners: show them
            log.exception("held banners not checked")
            arrivals, self._held = candidates, []
        if len(self._held) != before:
            log.info("%d banner(s) waiting (presenting or alerts paused)", len(self._held))
        try:
            if arrivals:
                now = time.time()
                self._add([with_current_lead(b, now) for b in arrivals])
        except Exception:
            log.exception("banner update failed")
        try:  # never while you present, not even a kind that may show then
            self._nudge_left_alone(time.time(), lambda b: self._hold(b) or presenting())
        except Exception:
            log.exception("nudge failed")
        # Banners can only steal focus while they exist; tick slowly when none are up.
        self._after(BUSY_TICK_MS if self._cards or self._bar else IDLE_TICK_MS, self._drain)

    def _nudge_left_alone(self, now: float, quiet) -> None:
        """Each alert that stays until you act gets one nudge per interval while it is left alone:
        not the app's own notices, not one under the pointer (being read), and not while you
        present or alerts are paused (that interval is skipped, not saved up)."""
        every = self._nudge_every
        if not every:
            return
        for card in list(self._cards):
            if card._closing or card.banner.seconds > 0 or card.banner.source == "app":
                continue
            if card.hovered:
                card.nudge_from = now
            if now - card.nudge_from < every:
                continue
            card.nudge_from = now
            if not quiet(card.banner):
                log.debug("banner nudged")
                self._nudge(card)

    def _nudge(self, card) -> None:
        """One nudge: the card's border turns orange (until you act on it) and it shakes once,
        through the same _place hook the slide-in uses."""
        card.mark_left_alone()
        for step, dx in enumerate(SHAKE):
            self._after(step * SHAKE_STEP_MS, functools.partial(self._shake_to, card, self._px(dx)))

    @staticmethod
    def _shake_to(card, dx: int) -> None:
        if not (card._gone or card._closing):
            card._place(card._x + dx, card._y)

    def _px(self, value: float) -> int:
        return int(round(value * self.scale))

    def _add(self, arrivals: list[Banner]) -> None:
        """Show a batch (oldest first): windows only for the visible slots, one sound."""
        self._palette = _palette(dark_mode())  # follow theme changes
        visible = [c.banner for c in self._cards]
        new_on_top, keep, self._waiting = plan_stack(arrivals, visible, self._waiting)
        for card in self._cards[keep:]:  # pushed behind the bar
            card.close(animate=False, relayout=False)  # also cancels its auto-close timer
        new_cards = [self._card(banner) for banner in new_on_top]
        self._cards = new_cards + self._cards[:keep]
        self._layout(new=set(new_cards))
        if self._sound:
            play_alert_sound()

    def _clear(self, match) -> None:
        """Close matching banners everywhere: on screen, waiting, snoozed and held back."""
        self._snoozed.drop(match)
        self._held = [b for b in self._held if not match(b)]
        self._clear_stack(match)

    def _clear_stack(self, match) -> None:
        """Only what the stack shows (the bar's "Clear all" keeps snoozed banners)."""
        self._waiting = [b for b in self._waiting if not match(b)]
        for card in [c for c in self._cards if match(c.banner)]:
            card.close(animate=False, relayout=False)
        self._refill()
        self._layout()

    def _refill(self) -> None:
        while len(self._cards) < MAX_VISIBLE and self._waiting:
            self._cards.append(self._card(self._waiting.pop(0)))

    def _layout(self, new: "set[_Card] | None" = None) -> None:
        width, gap, margin = self._px(BASE_W), self._px(BASE_GAP), self._px(BASE_MARGIN)
        if self._waiting:
            if self._bar is None:
                self._bar = self._more_bar()
            self._bar.set_count(len(self._waiting))
        elif self._bar is not None:
            self._bar.destroy()
            self._bar = None
        items = list(self._cards) + ([self._bar] if self._bar else [])
        positions = stack_positions(work_area(), [i.height for i in items], width, margin, gap)
        for item, (x, y) in zip(items, positions):
            item.move(x, y, slide_in=bool(new) and item in new)
        self.guard_focus()

    def _closed(self, card: "_Card", relayout: bool = True) -> None:
        if card in self._cards:
            self._cards.remove(card)
        if relayout:
            self._refill()
            self._layout()

    def _snooze(self, card: "_Card", minutes: float) -> None:
        if card._closing:  # cleared (read elsewhere) while fading out: nothing to bring back
            return
        self._snoozed.add(card.banner, time.time() + minutes * 60)
        log.info("banner snoozed for %s min", minutes)
        card.close()

    def can_park(self, banner: Banner) -> bool:
        """Park is offered on alerts, not on the app's own notices (set-up, sign-in)."""
        return self._on_park is not None and banner.source != "app"

    def _park(self, card: "_Card") -> None:
        """Park: a snooze that never ends. The banner goes to the Parked list until you deal with it."""
        if card._closing or not self.can_park(card.banner):
            return
        try:
            self._on_park(card.banner)
        except Exception:  # not saved: keep the banner on screen rather than lose it
            log.exception("banner not parked")
            return
        card.close()

    def _clicked(self, card: "_Card") -> None:
        try:
            banner = card.banner
            if banner.action is not None:
                banner.action()
            else:
                self._on_click(banner.url)
        except Exception:
            log.exception("open from banner failed")
        group = card.banner.group
        if group:
            self._clear(lambda b: b.group == group)  # the whole conversation is now open
        else:
            card.close()


# ------------------------------------------------------------------ windows

class _Window:
    """Borderless, top-most, never-activated Tk toplevel."""

    def __init__(self, mgr: PopupManager, height: int | None = None):
        tk = mgr._tk
        self.mgr = mgr
        self._x = self._y = None
        self._gone = False
        top = tk.Toplevel(mgr.root)
        top.withdraw()
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.attributes("-alpha", 0.0)
        top.configure(bg=mgr._palette["border"])
        self.top = top
        self.height = height or 0

    def _finish(self) -> None:
        self.top.update_idletasks()
        self.height = max(self.height, self.top.winfo_reqheight())
        self.top.geometry(f"{self.mgr._px(BASE_W)}x{self.height}+-10000+-10000")
        self._hwnd = _user32.GetParent(self.top.winfo_id()) or self.top.winfo_id()
        _no_activate(self._hwnd)
        try:  # Windows 11 rounded corners
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(self._hwnd, 33, ctypes.byref(pref), 4)
        except OSError:
            pass

    def move(self, x: int, y: int, slide_in: bool = False) -> None:
        if self._gone:
            return
        first = self._x is None
        self._x, self._y = x, y
        if first:
            _user32.ShowWindow(self._hwnd, _SW_SHOWNOACTIVATE)  # visible without taking focus
        if first and slide_in:
            self._animate(0)
        else:
            self._place(x, y)
            self.top.attributes("-alpha", 0.97)

    def _place(self, x: int, y: int) -> None:
        _user32.SetWindowPos(self._hwnd, _HWND_TOPMOST, x, y, 0, 0, _SWP_NOSIZE | _SWP_NOACTIVATE)

    def _animate(self, step: int, steps: int = 9) -> None:
        if self._gone:
            return
        t = (step + 1) / steps
        ease = 1 - (1 - t) ** 3
        self._place(self._x + int(self.mgr._px(28) * (1 - ease)), self._y)
        self.top.attributes("-alpha", 0.97 * ease)
        self.mgr.guard_focus()
        if step + 1 < steps:
            self.top.after(16, self._animate, step + 1, steps)

    def destroy(self) -> None:
        if not self._gone:
            self._gone = True
            self.top.destroy()
            self.mgr.guard_focus()


class _Card(_Window):
    def __init__(self, mgr: PopupManager, banner: Banner):
        super().__init__(mgr, height=mgr._px(BASE_H))
        tk, p, px = mgr._tk, mgr._palette, mgr._px
        self.banner = banner
        self._timer = None
        self._closing = False
        self.nudge_from = time.time()  # left alone since: on screen now
        self.hovered = False  # the pointer is on it: being read, so not left alone

        # The border is the toplevel's colour around the inner frame; the inner frame's own ring
        # is the background colour, so it shows only when a nudge turns both orange (2 px).
        inner = tk.Frame(self.top, bg=p["bg"], padx=px(12), pady=px(10), highlightthickness=1,
                         highlightbackground=p["bg"], highlightcolor=p["bg"])
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        self._inner = inner
        photo = mgr._photos.get(banner.source) or mgr._photos.get("chat")
        if photo is not None:
            tk.Label(inner, image=photo, bg=p["bg"]).pack(side="left", anchor="n", padx=(0, px(10)))
        text = tk.Frame(inner, bg=p["bg"])
        text.pack(side="left", fill="both", expand=True)

        head = tk.Frame(text, bg=p["bg"])
        head.pack(fill="x")
        # pack hands out space in packing order: the fixed-width cross and time go first, so if
        # the row is ever too narrow it is the app label that gets cut, never them.
        close_btn = tk.Label(head, text="✕", bg=p["bg"], fg=p["meta"], font=("Segoe UI", 10),
                             cursor="hand2", padx=px(2))
        close_btn.pack(side="right")
        tk.Label(head, text=time.strftime("%H:%M", time.localtime(banner.at)), bg=p["bg"], fg=p["meta"],
                 font=("Segoe UI", 8)).pack(side="right", padx=px(6))
        tk.Label(head, text=banner_label(banner), bg=p["bg"], fg=p["meta"], font=("Segoe UI", 8)).pack(side="left")

        wrap = px(BASE_W) - px(36 + 10 + 24 + 4)
        tk.Label(text, text=clip(banner.title, 60), bg=p["bg"], fg=p["title"], anchor="w",
                 font=("Segoe UI Semibold", 10)).pack(fill="x", pady=(px(1), 0))
        tk.Label(text, text=clip(banner.body, 120), bg=p["bg"], fg=p["body"], anchor="w",
                 justify="left", wraplength=wrap, font=("Segoe UI", 9)).pack(fill="x")

        # Footer, full text width: Snooze and Park; Snooze's choices replace both.
        foot = tk.Frame(text, bg=p["bg"])
        foot.pack(fill="x", pady=(px(4), 0))
        _link(mgr, foot, "Snooze", lambda: self._show_snooze_choices(foot), SNOOZE_FONT).pack(side="left")
        if mgr.can_park(banner):
            _link(mgr, foot, "Park", lambda: mgr._park(self), SNOOZE_FONT).pack(side="left", padx=(px(12), 0))

        # Tk passes a click on any child to its toplevel's bindings too, so "open" is bound once,
        # on the toplevel. The cross handles its own click and returns "break" so the click
        # stops there (before, the cross closed the banner and then opened the conversation).
        self.top.bind("<Button-1>", lambda _e: mgr._clicked(self))
        close_btn.bind("<Button-1>", self._close_clicked)
        # Same reason: children's Enter/Leave reach the toplevel too.
        self.top.bind("<Enter>", self._hover_on)
        self.top.bind("<Leave>", self._hover_off)
        self.top.configure(cursor="hand2")  # children without their own cursor use it
        self._finish()
        self._start_timer()

    def mark_left_alone(self) -> None:
        """An orange border, until you act on the banner."""
        if not self._gone:
            self.top.configure(bg=NUDGE_COLOUR)
            self._inner.configure(highlightbackground=NUDGE_COLOUR, highlightcolor=NUDGE_COLOUR)

    def _close_clicked(self, _event=None) -> str:
        self.close()
        return "break"  # do not let the click reach the toplevel's "open" binding

    def _show_snooze_choices(self, foot) -> None:
        """Replace the Snooze link with the choices, in the footer (a Tk menu would take focus)."""
        mgr = self.mgr
        for widget in foot.winfo_children():
            widget.destroy()
        foot.bind("<Button-1>", lambda _e: "break")  # a near miss between choices must not open it
        for text, minutes in SNOOZE_CHOICES:
            _link(mgr, foot, text, lambda m=minutes: mgr._snooze(self, m),
                  SNOOZE_FONT).pack(side="left", padx=(0, mgr._px(12)))

    def _start_timer(self) -> None:
        if self.banner.seconds > 0:
            self._timer = self.top.after(int(self.banner.seconds * 1000), self.close)

    def _hover_on(self, _event=None) -> None:
        self.hovered = True
        if self._timer:
            self.top.after_cancel(self._timer)
            self._timer = None

    def _hover_off(self, _event=None) -> None:
        x, y = self.top.winfo_pointerxy()
        under = str(self.top.winfo_containing(x, y) or "")
        if under == str(self.top) or under.startswith(str(self.top) + "."):
            return
        self.hovered = False
        if not self._timer and not self._closing:
            self._start_timer()

    def close(self, animate: bool = True, relayout: bool = True) -> None:
        if self._closing:
            return
        self._closing = True
        if self._timer:
            self.top.after_cancel(self._timer)
        self.mgr._closed(self, relayout=relayout)
        if animate:
            self._fade(0.97)
        else:
            self.destroy()

    def _fade(self, alpha: float) -> None:
        alpha -= 0.12
        if alpha <= 0:
            self.destroy()
            return
        self.top.attributes("-alpha", alpha)
        self.top.after(16, self._fade, alpha)


def _link(mgr: PopupManager, parent, text: str, on_click, font: tuple):
    """A clickable text link. Its click stops at the link ("break"), so it never also
    reaches the banner's own "open" binding on the toplevel."""
    label = mgr._tk.Label(parent, text=text, bg=mgr._palette["bg"], fg=mgr._palette["link"],
                          font=font, cursor="hand2")
    label.bind("<Button-1>", lambda _e: (on_click(), "break")[1])
    return label


class _MoreBar(_Window):
    """'+N more' bar under the stack, with Clear all."""

    def __init__(self, mgr: PopupManager):
        super().__init__(mgr, height=mgr._px(BASE_BAR_H))
        tk, p, px = mgr._tk, mgr._palette, mgr._px
        inner = tk.Frame(self.top, bg=p["bg"], padx=px(12))
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        self._label = tk.Label(inner, text="", bg=p["bg"], fg=p["meta"], font=("Segoe UI", 9))
        self._label.pack(side="left")
        _link(mgr, inner, "Clear all", lambda: mgr._clear_stack(lambda b: True),
              ("Segoe UI Semibold", 9)).pack(side="right")
        self._finish()

    def set_count(self, n: int) -> None:
        self._label.configure(text=f"+{n} more notification{'s' if n != 1 else ''}")


# ------------------------------------------------------------------ demo

_SAMPLES = [
    ("@ Demo sender in Team Dev", "@Alex Doe can you check the prod release notes before 4 pm?"),
    ("Demo sender", "Direct message sample. Click to open Chat, ✕ to dismiss."),
    ("Demo sender", "Prod release — Hi Alex, the notes are ready for review"),
    ("In 10 min: Sprint planning", "11:30–12:00 · Google Meet"),
]


def demo_banners(count: int) -> list[Banner]:
    """Sample banners for --demo: Chat, email and calendar ones, in three groups."""
    out = []
    for i in range(count):
        title, body = _SAMPLES[i % len(_SAMPLES)]
        source = {2: "mail", 3: "calendar"}.get(i % len(_SAMPLES), "chat")
        out.append(Banner(title, f"{body} (#{i + 1})", "https://chat.google.com/", f"demo{i % 3}", source))
    return out


def demo(count: int = 6, seconds: float = 6) -> dict:
    """Show sample banners (stacking past MAX_VISIBLE); report whether focus stayed put."""
    from . import config, icons

    before = foreground_window()
    mgr = PopupManager(on_click=lambda url: None, sound=True, icon_images=icons.banner_icons(config.load()))
    if mgr.failed:
        return {"shown": False}
    for banner in demo_banners(count):
        mgr._queue.put(("show", banner))
        time.sleep(0.6)
    time.sleep(1.0)
    after = foreground_window()
    result = {"shown": True, "visible": len(mgr._cards), "waiting": len(mgr._waiting),
              "focus_kept": before == after,
              "focus_taken_by_banner": window_thread(after) == mgr._thread_id, "quiet_now": quiet_now()}
    time.sleep(seconds)
    mgr.clear_all()
    time.sleep(0.5)
    return result
