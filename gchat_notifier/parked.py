"""Parked banners: put away with Park to act on later, kept until you remove them.

The list lives in parked.json in the settings folder and is shared by the tray app (Park,
and "read elsewhere") and the Parked window (a separate process, like Settings). Every change
is load, change, save under a short lock file, so neither side loses the other's change.
"Read" and "unread" are this list's own marks: the app only reads from Google.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields

from .config import PARKED_FILE, write_atomic

log = logging.getLogger(__name__)

MAX_PARKED = 500  # past this, the oldest read ones go first; unread ones only if none is read
_LOCK_WAIT, _LOCK_STALE = 3.0, 10.0  # seconds: wait for the other process; a leftover lock older than this is ignored
_thread_lock = threading.Lock()  # the tray app's banner and poller threads


@dataclass
class Parked:
    title: str
    body: str
    url: str
    source: str = "chat"  # "chat" | "mail" | "calendar": label and icon, as on the banner
    group: str = ""  # the conversation or email: reading it elsewhere marks it read here
    at: float = 0.0  # when the alert arrived
    parked_at: float = field(default_factory=time.time)
    read_at: float = 0.0  # 0: unread
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def read(self) -> bool:
        return self.read_at > 0


_FIELDS = {f.name for f in fields(Parked)}
_TEXT = ("title", "body", "url", "source", "group", "id")


def _from_dict(item) -> Parked | None:
    """An entry as saved; None for anything else (the file is ours, but may be hand-edited)."""
    try:
        entry = Parked(**{k: v for k, v in item.items() if k in _FIELDS})
    except (AttributeError, TypeError):
        return None
    ok = all(isinstance(getattr(entry, k), str) for k in _TEXT) and \
        all(isinstance(v, (int, float)) for v in (entry.at, entry.parked_at, entry.read_at))
    return entry if ok else None


def mtime() -> int | None:
    """The list file's change stamp (None if there is none): watchers re-read when it moves."""
    try:
        return PARKED_FILE.stat().st_mtime_ns
    except OSError:
        return None


def load() -> list[Parked]:
    """The parked list, oldest parked first; [] if there is none or it cannot be read."""
    try:
        data = json.loads(PARKED_FILE.read_bytes().decode("utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("parked.json unreadable, treated as empty: %s", exc)
        return []
    items = data.get("parked") if isinstance(data, dict) else None
    return [p for p in map(_from_dict, items if isinstance(items, list) else []) if p is not None]


def _save(entries: list[Parked]) -> None:
    data = json.dumps({"parked": [asdict(p) for p in entries]}, ensure_ascii=False)
    write_atomic(PARKED_FILE, data.encode("utf-8"))


@contextlib.contextmanager
def _locked():
    """Both processes: a lock file created exclusively, waited for briefly; one left behind by a
    crash is ignored once it is old."""
    lock = PARKED_FILE.with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _LOCK_WAIT
    with _thread_lock:
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > _LOCK_STALE:
                        lock.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue  # just released
                if time.monotonic() > deadline:
                    raise TimeoutError("parked list is busy") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)


def _update(change) -> list[Parked]:
    """Load, let change(entries) edit the list in place (True: something changed), save. The list after."""
    with _locked():
        entries = load()
        if change(entries):
            _save(entries)
        return entries


def add(banner) -> list[Parked]:
    """Park a banner (any object with title, body, url, source, group and at). The list after."""
    def change(entries):
        entries.append(Parked(title=banner.title, body=banner.body, url=banner.url, source=banner.source,
                              group=banner.group, at=banner.at))
        while len(entries) > MAX_PARKED:  # oldest read one first; an unread one only if none is read
            entries.remove(next((p for p in entries if p.read), entries[0]))
        return True

    entries = _update(change)
    log.info("banner parked (%d parked)", len(entries))
    return entries


def set_read(entry_id: str, read: bool) -> None:
    def change(entries):
        hits = [p for p in entries if p.id == entry_id and p.read != read]
        for p in hits:
            p.read_at = time.time() if read else 0.0
        return bool(hits)

    _update(change)


def mark_read_groups(groups) -> bool:
    """Conversations or emails read elsewhere: their unread parked items become read. True if any did."""
    wanted, now, marked = set(groups), time.time(), False

    def change(entries):
        nonlocal marked
        hits = [p for p in entries if not p.read and p.group and p.group in wanted]
        for p in hits:
            p.read_at = now
        marked = bool(hits)
        return marked

    _update(change)
    return marked


def remove(entry_ids) -> None:
    gone = set(entry_ids)

    def change(entries):
        before = len(entries)
        entries[:] = [p for p in entries if p.id not in gone]
        return len(entries) != before

    _update(change)


def unread_count(entries: list[Parked] | None = None) -> int:
    return sum(1 for p in (load() if entries is None else entries) if not p.read)


def in_window_order(entries: list[Parked]) -> list[Parked]:
    """Unread first, then read; newest parked first within each."""
    return sorted(entries, key=lambda p: (p.read, -p.parked_at))
