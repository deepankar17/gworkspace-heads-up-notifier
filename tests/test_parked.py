import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from gchat_notifier import parked, parked_window, popup
from gchat_notifier.popup import Banner


def banner(title="Priya Shah", source="chat", at=1000.0, group="spaces/A"):
    return Banner(title, "Can you approve the release notes?", "https://chat.google.com/room/A", group, source, at=at)


class TempList(unittest.TestCase):
    """A parked.json of its own for each test."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "parked.json"
        patcher = mock.patch.object(parked, "PARKED_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)


class ParkedListTests(TempList):
    def test_parked_banner_is_kept_with_its_dates(self):
        [entry] = parked.add(banner())
        [back] = parked.load()
        self.assertEqual(back, entry)
        self.assertEqual((back.title, back.source, back.url, back.group, back.at),
                         ("Priya Shah", "chat", "https://chat.google.com/room/A", "spaces/A", 1000.0))
        self.assertGreater(back.parked_at, 1000.0)
        self.assertFalse(back.read)
        self.assertEqual(parked.unread_count(), 1)
        self.assertFalse(self.path.with_suffix(".lock").exists())  # lock released

    def test_read_unread_and_remove(self):
        parked.add(banner("A"))
        a, b = parked.add(banner("B"))
        parked.set_read(a.id, True)
        self.assertEqual([p.read for p in parked.load()], [True, False])
        self.assertEqual(parked.unread_count(), 1)
        parked.set_read(a.id, False)  # keep it as unread
        self.assertEqual(parked.unread_count(), 2)
        parked.remove([b.id])  # close without reading
        self.assertEqual([p.title for p in parked.load()], ["A"])

    def test_no_change_means_no_write(self):
        [a] = parked.add(banner())
        stamp = parked.mtime()
        time.sleep(0.02)
        parked.set_read(a.id, False)  # already unread
        parked.remove(["no-such-id"])
        self.assertEqual(parked.mtime(), stamp)  # the other process is not woken for nothing

    def test_read_elsewhere_marks_read_and_keeps_it(self):
        parked.add(banner("chat", group="spaces/A"))
        parked.add(banner("mail", source="mail", group="mail:m1"))
        self.assertTrue(parked.mark_read_groups(["spaces/A"]))
        self.assertEqual({p.title: p.read for p in parked.load()}, {"chat": True, "mail": False})
        self.assertFalse(parked.mark_read_groups(["spaces/A", "spaces/Z"]))  # nothing new to mark

    def test_nothing_new_to_mark_within_the_same_clock_tick(self):
        parked.add(banner("chat", group="spaces/A"))
        with mock.patch.object(parked.time, "time", return_value=5000.0):  # both calls in one tick
            self.assertTrue(parked.mark_read_groups(["spaces/A"]))
            self.assertFalse(parked.mark_read_groups(["spaces/A"]))

    def test_window_order_unread_first_newest_first(self):
        old, new, done = (parked.Parked("old", "", "u", parked_at=1.0), parked.Parked("new", "", "u", parked_at=3.0),
                          parked.Parked("done", "", "u", parked_at=5.0, read_at=6.0))
        self.assertEqual([p.title for p in parked.in_window_order([old, done, new])], ["new", "old", "done"])

    def test_cap_drops_read_ones_first(self):
        with mock.patch.object(parked, "MAX_PARKED", 3):
            for name in ("a", "b", "c"):
                parked.add(banner(name))
            parked.set_read(parked.load()[1].id, True)  # "b" is read
            parked.add(banner("d"))
            self.assertEqual([p.title for p in parked.load()], ["a", "c", "d"])  # unread "a" kept
            parked.add(banner("e"))  # none read: the oldest goes
            self.assertEqual([p.title for p in parked.load()], ["c", "d", "e"])

    def test_damaged_file_or_entries_do_not_break_it(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(parked.load(), [])
        good = {"title": "ok", "body": "", "url": "u"}
        self.path.write_text("﻿" + json.dumps({"parked": [good, {"title": 3}, "x", {"body": "no title"}]}),
                             encoding="utf-8")  # with a BOM, as Notepad saves it
        self.assertEqual([p.title for p in parked.load()], ["ok"])
        parked.add(banner("after"))  # still writable
        self.assertEqual([p.title for p in parked.load()], ["ok", "after"])

    def test_lock_waits_for_the_other_process_and_ignores_a_stale_one(self):
        lock = self.path.with_suffix(".lock")
        lock.write_text("")  # the Parked window is saving
        with mock.patch.object(parked, "_LOCK_WAIT", 0.1), self.assertRaises(OSError):
            parked.add(banner())
        old = time.time() - parked._LOCK_STALE - 5  # left behind by a crash
        os.utime(lock, (old, old))
        parked.add(banner())
        self.assertEqual(len(parked.load()), 1)
        self.assertFalse(lock.exists())


class WhenTests(unittest.TestCase):
    def test_dates_read_naturally(self):
        now = time.mktime((2026, 12, 3, 15, 0, 0, 0, 0, -1))
        at = lambda *ymdhm: time.mktime((*ymdhm, 0, 0, 0, -1))
        self.assertEqual(parked_window.when(at(2026, 12, 3, 10, 42), now), "Today 10:42")
        self.assertEqual(parked_window.when(at(2026, 12, 2, 18, 5), now), "Yesterday 18:05")
        self.assertEqual(parked_window.when(at(2026, 12, 1, 9, 30), now), "Tue 1 Dec 09:30")
        self.assertEqual(parked_window.when(at(2025, 11, 28, 9, 30), now), "Fri 28 Nov 2025 09:30")
        self.assertEqual(parked_window.when(0, now), "unknown")

    def test_summary(self):
        entries = [parked.Parked("a", "", "u"), parked.Parked("b", "", "u", read_at=1.0)]
        self.assertEqual(parked_window.summary(entries), "2 parked · 1 unread")
        self.assertEqual(parked_window.summary([]), "")


class ParkOnBannerTests(unittest.TestCase):
    def manager(self, on_park):
        mgr = popup.PopupManager.__new__(popup.PopupManager)  # no Tk thread
        mgr._on_park = on_park
        return mgr

    def card(self, source="chat"):
        return mock.Mock(_closing=False, banner=banner(source=source))

    def test_park_saves_it_and_takes_the_banner_away(self):
        saved = []
        mgr, card = self.manager(saved.append), self.card()
        mgr._park(card)
        self.assertEqual(saved, [card.banner])
        card.close.assert_called_once()

    def test_not_saved_means_the_banner_stays(self):
        mgr, card = self.manager(mock.Mock(side_effect=OSError("disk full"))), self.card()
        with self.assertLogs(popup.log, "ERROR"):
            mgr._park(card)
        card.close.assert_not_called()

    def test_no_park_on_the_apps_own_notices_or_without_a_list(self):
        self.assertFalse(self.manager(mock.Mock()).can_park(banner(source="app")))
        self.assertTrue(self.manager(mock.Mock()).can_park(banner(source="mail")))
        self.assertFalse(self.manager(None).can_park(banner()))


@unittest.skipUnless(os.environ.get("GCHAT_UI_TESTS") == "1", "opens a real window; set GCHAT_UI_TESTS=1")
class ParkedWindowTests(TempList):
    def test_open_marks_read_mark_unread_and_remove(self):
        import tkinter as tk

        parked.add(banner("A"))
        a, b = parked.add(banner("B", source="mail"))
        with mock.patch.object(parked_window.launcher, "open_url") as open_url:
            root = tk.Tk()
            try:
                window = parked_window.ParkedWindow(root, {}, {})
                root.update()
                self.assertEqual(window.count_label.cget("text"), "2 parked · 2 unread")
                window.open(a)
                open_url.assert_called_once_with({}, a.url)
                self.assertEqual({p.title: p.read for p in parked.load()}, {"A": True, "B": False})
                self.assertEqual(window.count_label.cget("text"), "2 parked · 1 unread")
                window.mark(parked.load()[0], False)  # keep it as unread
                self.assertEqual(parked.unread_count(), 2)
                window.remove(b)  # close without reading
                self.assertEqual([p.title for p in parked.load()], ["A"])
                with mock.patch.object(parked, "_LOCK_WAIT", 0.05):  # the tray app is saving
                    self.path.with_suffix(".lock").write_text("")
                    window.remove(parked.load()[0])
                self.assertIn("try again", window.message.cget("text"))
                self.path.with_suffix(".lock").unlink()
                window.remove(parked.load()[0])
                root.update()
                self.assertEqual(window.message.cget("text"), "")
                texts = [w.cget("text") for w in window.rows.winfo_children() if w.winfo_class() == "TLabel"]
                self.assertEqual(texts, [parked_window.EMPTY_TEXT])
                pending = root.tk.call("after", "info")
                self.assertEqual(len(pending), 1, "one refresh timer, however many buttons were pressed")
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
