"""Real-window click tests for the banners. They show banners on screen briefly, so they run
only when GCHAT_UI_TESTS=1 (e.g. before a release):

    PowerShell:  $env:GCHAT_UI_TESTS = "1"; .venv\\Scripts\\python.exe -m unittest tests.test_popup_clicks
    cmd:         set "GCHAT_UI_TESTS=1" && .venv\\Scripts\\python.exe -m unittest tests.test_popup_clicks
"""

import os
import sys
import threading
import time
import unittest

from gchat_notifier import config, icons, popup


OWN_CLICK = {"✕", "Snooze", "Park"}  # parts that handle their own click instead of opening


def _walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)


def _find(top, text):
    """The Label showing text (Tk thread only)."""
    return next(w for w in _walk(top) if w.winfo_class() == "Label" and w.cget("text") == text)


@unittest.skipUnless(os.environ.get("GCHAT_UI_TESTS") == "1", "shows real banners; set GCHAT_UI_TESTS=1")
@unittest.skipUnless(sys.platform == "win32", "the Tk banners of Windows; macOS: test_popup_mac")
class BannerClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.opened, cls.parked = [], []
        cls.mgr = popup.PopupManager(on_click=cls.opened.append, sound=False, on_park=cls.parked.append,
                                     icon_images=icons.banner_icons(config.load()))  # real icons: real widths

    def run_in_tk(self, fn, settle=0.0):
        """Run fn in the Tk thread and return its result; settle = extra time for what it set off."""
        box, failed, done = [], [], threading.Event()

        def call():
            try:
                box.append(fn())
            except Exception as exc:  # raised again below, in the test, with its real cause
                failed.append(exc)
            finally:
                done.set()

        self.mgr.root.after(0, call)
        self.assertTrue(done.wait(5), "Tk thread did not answer")
        if failed:
            raise failed[0]
        time.sleep(settle)
        return box[0]

    def show(self, group, source="chat"):
        self.mgr._queue.put(("show", popup.Banner("T", "B", "https://chat.google.com/", group, source)))
        time.sleep(0.8)  # next tick + slide-in
        return self.mgr._cards[0]

    def clear(self):
        self.mgr.clear_all()
        time.sleep(0.4)

    def click(self, widget):
        self.run_in_tk(lambda: widget.event_generate("<Button-1>", x=2, y=2), settle=0.4)

    def label(self, card, text):
        return self.run_in_tk(lambda: _find(card.top, text))

    def test_a_nudge_shakes_once_and_leaves_an_orange_border(self):
        import ctypes
        from ctypes import wintypes

        card = self.show("nudge")
        x = card._x
        self.assertLess(abs(card.nudge_from - time.time()), 5)  # left alone since it showed
        place, seen = card._place, []

        def place_and_look(px, py):  # where Windows really put it, step by step
            place(px, py)
            rect = wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(wintypes.HWND(card._hwnd), ctypes.byref(rect))
            seen.append(rect.left)

        card._place = place_and_look
        self.run_in_tk(lambda: self.mgr._nudge(card))
        time.sleep(len(popup.SHAKE) * popup.SHAKE_STEP_MS / 1000 + 0.3)
        self.assertEqual(len(seen), len(popup.SHAKE))
        self.assertNotEqual(min(seen), max(seen))  # it shook
        self.assertEqual(seen[-1], x)  # and came back
        self.assertEqual(self.run_in_tk(lambda: card.top.cget("bg")), popup.NUDGE_COLOUR)
        self.clear()

    def test_cross_closes_without_opening(self):
        self.opened.clear()
        card = self.show("cross")
        self.click(self.label(card, "✕"))
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)

    def test_near_miss_between_snooze_choices_does_nothing(self):
        self.opened.clear()
        card = self.show("miss")
        self.click(self.label(card, "Snooze"))
        foot = self.run_in_tk(lambda: _find(card.top, "5 min").master)
        self.click(foot)  # the picker row itself, not a choice
        self.assertEqual(self.opened, [])
        self.assertIn(card, self.mgr._cards)
        self.clear()

    def test_snooze_hides_the_banner_and_brings_it_back(self):
        self.opened.clear()
        card = self.show("snooze")
        self.click(self.label(card, "Snooze"))
        self.assertIn(card, self.mgr._cards)  # choices shown, banner still up
        self.click(self.label(card, "15 min"))
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)
        self.assertEqual(len(self.mgr._snoozed), 1)
        self.assertEqual(self.run_in_tk(lambda: self.mgr._snoozed.pop_due(time.time() + 14 * 60)), [])
        self.run_in_tk(lambda: [self.mgr._snoozed.add(b, 0) for b in self.mgr._snoozed.pop_due(float("inf"))])
        time.sleep(0.8)  # the next tick shows it again
        self.assertEqual([c.banner.group for c in self.mgr._cards][:1], ["snooze"])
        self.clear()

    def test_park_takes_the_banner_away_without_opening_it(self):
        self.opened.clear()
        self.parked.clear()
        card = self.show("park")
        self.click(self.label(card, "Park"))
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)
        self.assertEqual([b.group for b in self.parked], ["park"])
        app_notice = self.show("system", source="app")  # the app's own notices: Snooze only
        self.assertRaises(StopIteration, self.label, app_notice, "Park")
        self.clear()

    def test_nothing_on_any_banner_is_cut_off(self):
        for source in ("chat", "mail", "calendar"):  # "GOOGLE CALENDAR" is the longest header
            with self.subTest(source=source):
                card = self.show("fit", source)
                self.click(self.label(card, "Snooze"))

                def cut():  # a label is cut if it ends past its row or past the banner window
                    card.top.update_idletasks()
                    edge = card.top.winfo_rootx() + card.top.winfo_width()
                    return [w.cget("text") for w in _walk(card.top) if w.winfo_class() == "Label"
                            and w.winfo_rootx() + w.winfo_reqwidth()
                            > min(edge, w.master.winfo_rootx() + w.master.winfo_width())]

                self.assertIn("1 hour", self.run_in_tk(lambda: [w.cget("text") for w in _walk(card.top)
                                                               if w.winfo_class() == "Label"]))
                self.assertEqual(self.run_in_tk(cut), [])
                self.clear()

    def test_snooze_on_a_closing_banner_is_ignored(self):
        card = self.show("fading")
        self.click(self.label(card, "Snooze"))
        choice = self.label(card, "1 hour")
        self.run_in_tk(lambda: (card.close(),  # fades out for ~130 ms, still clickable
                                choice.event_generate("<Button-1>", x=2, y=2)), settle=0.4)
        self.assertEqual(len(self.mgr._snoozed), 0)

    def test_cleared_while_snoozed_stays_away(self):
        card = self.show("gone")
        self.click(self.label(card, "Snooze"))
        self.click(self.label(card, "5 min"))
        self.mgr.clear_group("gone")  # read in Chat meanwhile
        time.sleep(0.6)
        self.assertEqual(len(self.mgr._snoozed), 0)

    def test_every_other_part_opens_exactly_once(self):
        probe = self.show("probe")
        count = self.run_in_tk(lambda: sum(1 for w in _walk(probe.top) if w.winfo_class() != "Label"
                                           or w.cget("text") not in OWN_CLICK))
        self.clear()
        for index in range(count):
            with self.subTest(part=index):
                self.opened.clear()
                card = self.show(f"part{index}")
                parts = self.run_in_tk(lambda: [w for w in _walk(card.top) if w.winfo_class() != "Label"
                                                or w.cget("text") not in OWN_CLICK])
                self.click(parts[index])
                self.assertEqual(len(self.opened), 1)
                self.clear()


if __name__ == "__main__":
    unittest.main()
