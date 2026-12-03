"""The Parked window (tray menu → Parked notifications…): the banners you parked, unread ones on
top, newest first, each with the date it arrived and was parked, and Open (marks it read), Mark
read / Mark unread, and Remove (without opening it).

A separate process, like Settings: it reads and writes parked.json (see parked.py), and the tray
app picks up the changes for its unread count.
"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from tkinter import ttk

from . import config, launcher
from . import parked as parked_list
from .popup import banner_label
from .settings import ERROR, HEADING_FONT, MAC, MUTED, run_window
from .watcher import clip

log = logging.getLogger(__name__)

TITLE = f"{config.DISPLAY_NAME} – Parked notifications"
READ_TEXT = "#8e8e93"
FONT, SMALL_FONT = (("Helvetica Neue", 13), ("Helvetica Neue", 10)) if MAC else (("Segoe UI", 10), ("Segoe UI", 8))
ICON_PX = 32
REFRESH_MS = 2000  # new parks (and changes from the tray app) show up this quickly
EMPTY_TEXT = ("Nothing parked. Click Park on a banner to keep it here until you have time for it; "
              "it stays until you remove it.")


def when(ts: float, now: float | None = None) -> str:
    """'Today 10:42', 'Yesterday 18:05', 'Mon 1 Dec 09:30', or with the year if not this year."""
    if not ts:
        return "unknown"
    now = time.time() if now is None else now
    day, today = time.localtime(ts), time.localtime(now)
    clock = time.strftime("%H:%M", day)
    if day[:3] == today[:3]:
        return f"Today {clock}"
    if day[:3] == time.localtime(now - 86400)[:3]:
        return f"Yesterday {clock}"
    date = f"{time.strftime('%a', day)} {day.tm_mday} {time.strftime('%b', day)}"
    return f"{date} {clock}" if day.tm_year == today.tm_year else f"{date} {day.tm_year} {clock}"


def summary(entries: list) -> str:
    return f"{len(entries)} parked · {parked_list.unread_count(entries)} unread" if entries else ""


class ParkedWindow:
    def __init__(self, root, cfg: dict, icon_images: dict | None = None):
        self.root, self.cfg = root, cfg
        root.title(TITLE)
        root.geometry("620x560")
        root.minsize(480, 320)
        self._photos = self._make_photos(icon_images or {})

        top = ttk.Frame(root, padding=(14, 12, 14, 6))
        top.pack(fill="x")
        self.count_label = ttk.Label(top, text="", font=HEADING_FONT)
        self.count_label.pack(side="left")
        self.clear_button = ttk.Button(top, text="Remove read", command=self.remove_read)
        self.clear_button.pack(side="right")
        self.message = ttk.Label(root, text="", foreground=ERROR, padding=(14, 0))
        self.message.pack(fill="x")

        holder = ttk.Frame(root)
        holder.pack(fill="both", expand=True, padx=(14, 4), pady=(0, 12))
        self.canvas = tk.Canvas(holder, highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.rows = ttk.Frame(self.canvas)
        self._rows_id = self.canvas.create_window((0, 0), window=self.rows, anchor="nw")
        self.rows.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._rows_id, width=e.width))
        root.bind_all("<MouseWheel>", self._wheel)
        root.bind("<Escape>", lambda _e: root.destroy())
        self._stamp = parked_list.mtime()
        self._build()
        root.after(REFRESH_MS, self._poll)

    def _make_photos(self, icon_images: dict) -> dict:
        try:
            from PIL import ImageTk
            return {source: ImageTk.PhotoImage(image.resize((ICON_PX, ICON_PX)), master=self.root)
                    for source, image in icon_images.items() if image is not None}
        except Exception:  # icons are a nicety: the list works without them
            log.exception("parked window icons unavailable")
            return {}

    def _wheel(self, event) -> None:
        step = -int(event.delta / 120) if abs(event.delta) >= 120 else -event.delta  # Windows / macOS
        self.canvas.yview_scroll(step, "units")

    # ---------------------------------------------------------------- list

    def _poll(self) -> None:
        """The one repeating check: rebuild when parked.json changed (a new park, read elsewhere)."""
        stamp = parked_list.mtime()
        if stamp != self._stamp:
            self._stamp = stamp
            self._build()
        self.root.after(REFRESH_MS, self._poll)

    def _build(self) -> None:
        """(Re)draw the list, keeping the scroll position."""
        entries = parked_list.in_window_order(parked_list.load())
        top = self.canvas.yview()[0]
        for child in self.rows.winfo_children():
            child.destroy()
        self.count_label.configure(text=summary(entries) or "Parked notifications")
        self.clear_button.state(["!disabled"] if any(p.read for p in entries) else ["disabled"])
        if not entries:
            ttk.Label(self.rows, text=EMPTY_TEXT, foreground=MUTED, wraplength=520, justify="left") \
                .pack(anchor="w", pady=20)
        now = time.time()
        for index, entry in enumerate(entries):
            if index:
                ttk.Separator(self.rows).pack(fill="x", pady=8)
            self._row(entry, now)
        self.rows.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(top)

    def _row(self, entry, now: float) -> None:
        row = ttk.Frame(self.rows)
        row.pack(fill="x")
        photo = self._photos.get(entry.source) or self._photos.get("chat")
        if photo is not None:
            ttk.Label(row, image=photo).pack(side="left", anchor="n", padx=(0, 10))
        buttons = ttk.Frame(row)
        buttons.pack(side="right", anchor="n", padx=(8, 4))
        ttk.Button(buttons, text="Open", width=12, command=lambda: self.open(entry)).pack(fill="x")
        ttk.Button(buttons, text="Mark unread" if entry.read else "Mark read", width=12,
                   command=lambda: self.mark(entry, not entry.read)).pack(fill="x", pady=2)
        ttk.Button(buttons, text="Remove", width=12, command=lambda: self.remove(entry)).pack(fill="x")

        text = ttk.Frame(row)
        text.pack(side="left", fill="x", expand=True)
        meta = f"{banner_label(entry)}  ·  arrived {when(entry.at, now)}  ·  parked {when(entry.parked_at, now)}"
        ttk.Label(text, text=meta, foreground=MUTED, font=SMALL_FONT).pack(anchor="w")
        colour = READ_TEXT if entry.read else ""
        ttk.Label(text, text=clip(entry.title, 90), foreground=colour, wraplength=400, justify="left",
                  font=FONT if entry.read else HEADING_FONT).pack(anchor="w", pady=(2, 0))
        if entry.body:
            ttk.Label(text, text=clip(entry.body, 240), foreground=colour, wraplength=400, justify="left",
                      font=FONT).pack(anchor="w")
        if entry.read:
            ttk.Label(text, text=f"Read {when(entry.read_at, now)}", foreground=MUTED,
                      font=SMALL_FONT).pack(anchor="w", pady=(2, 0))

    # ---------------------------------------------------------------- actions

    def _change(self, action, *args) -> None:
        """Run a change to the list, say so if it could not be saved, and redraw."""
        try:
            action(*args)
            self.message.configure(text="")
        except OSError as exc:  # busy (the tray app is saving) or unwritable
            log.warning("parked list not changed: %s", exc)
            self.message.configure(text="Could not save that change. Please try again.")
        self._stamp = parked_list.mtime()  # our own change: no second redraw from the poll
        self._build()

    def open(self, entry) -> None:
        try:
            launcher.open_url(self.cfg, entry.url)
        except Exception:
            log.exception("open from the parked list failed")
            self.message.configure(text="Could not open it.")
            return
        self._change(parked_list.set_read, entry.id, True)

    def mark(self, entry, read: bool) -> None:
        self._change(parked_list.set_read, entry.id, read)

    def remove(self, entry) -> None:
        self._change(parked_list.remove, [entry.id])

    def remove_read(self) -> None:
        self._change(lambda: parked_list.remove([p.id for p in parked_list.load() if p.read]))


def run(cfg: dict) -> int:
    from . import icons

    return run_window("Local\\gchat-notifier-parked", TITLE,
                      lambda root: ParkedWindow(root, cfg, icons.banner_icons(cfg)))
