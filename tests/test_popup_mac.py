"""Real-window tests for the macOS banners (AppKit panels). They show banners on screen briefly,
so they run only on a Mac with GCHAT_UI_TESTS=1 (the macOS CI job sets it):

    GCHAT_UI_TESTS=1 .venv/bin/python -m unittest tests.test_popup_mac

Clicks go straight to the banner's click handler at a point inside it (posting real mouse
events would need Accessibility permission); everything else is the real thing.
"""

import os
import sys
import time
import unittest

URL = "https://chat.google.com/room/A"


def pump(seconds: float) -> None:
    """Let the main run loop work (timers: the queue reader, slide-in, auto-close)."""
    from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        NSRunLoop.currentRunLoop().runMode_beforeDate_(NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(0.02))


def centre(frame):
    x, y, w, h = frame
    return x + w / 2, y + h / 2


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("GCHAT_UI_TESTS") == "1",
                     "shows real banners on a Mac; set GCHAT_UI_TESTS=1")
class MacBannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

        from gchat_notifier import config, icons, popup_mac
        cls.popup_mac = popup_mac
        cls.app = NSApplication.sharedApplication()
        cls.app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        cls.opened, cls.parked = [], []
        cls.mgr = popup_mac.MacPopupManager(on_click=cls.opened.append, sound=False,
                                            icon_images=icons.banner_icons(config.load()),
                                            on_park=cls.parked.append)
        assert not cls.mgr.failed

    def tearDown(self):
        self.mgr.clear_all()
        pump(0.4)
        self.opened.clear()
        self.parked.clear()

    def show(self, group, source="chat", seconds=0, body="B"):
        self.mgr.show("Title", body, URL, group, source, seconds=seconds)
        pump(0.8)  # next tick + slide-in
        return self.mgr._cards[0]

    def test_banner_is_on_screen_in_the_top_right_and_never_key(self):
        from gchat_notifier import macutil, popup
        card = self.show("look")
        self.assertTrue(card.panel.isVisible())
        deadline = time.monotonic() + 3  # the slide-in's timers run slower on a busy CI machine
        while card.panel.alphaValue() < 0.9 and time.monotonic() < deadline:
            pump(0.1)
        self.assertGreater(card.panel.alphaValue(), 0.9)
        self.assertFalse(card.panel.canBecomeKeyWindow())
        self.assertFalse(card.panel.isKeyWindow())
        visible = macutil.primary_screen().visibleFrame()
        frame = card.panel.frame()
        right_gap = visible.origin.x + visible.size.width - (frame.origin.x + frame.size.width)
        top_gap = visible.origin.y + visible.size.height - (frame.origin.y + frame.size.height)
        self.assertAlmostEqual(right_gap, popup.BASE_MARGIN, delta=1)
        self.assertAlmostEqual(top_gap, popup.BASE_MARGIN, delta=1)
        self.assertFalse(self.app.isActive())  # showing a banner never brings our app forward

    def test_cross_closes_without_opening(self):
        card = self.show("cross")
        card.clicked_at(*centre(card.close_target[0]))
        pump(0.3)
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)

    def test_click_on_the_text_opens_once_and_clears_the_conversation(self):
        first = self.show("space")
        second = self.show("space")
        second.clicked_at(self.popup_mac.BASE_W / 2, 32)  # the title
        pump(0.3)
        self.assertEqual(self.opened, [URL])
        self.assertNotIn(first, self.mgr._cards)
        self.assertNotIn(second, self.mgr._cards)

    def test_snooze_choices_and_near_miss(self):
        card = self.show("snooze")
        card.clicked_at(*centre(card.foot_targets[0][0]))  # "Snooze"
        self.assertIn(card, self.mgr._cards)
        foot_x, foot_y, foot_w, foot_h = card._foot_frame
        card.clicked_at(foot_x + foot_w - 2, foot_y + foot_h / 2)  # past the last choice: nothing
        self.assertEqual(self.opened, [])
        self.assertIn(card, self.mgr._cards)
        card.clicked_at(*centre(card.foot_targets[1][0]))  # "15 min"
        pump(0.3)
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)
        self.assertEqual(len(self.mgr._snoozed), 1)
        due = self.mgr._snoozed.pop_due(float("inf"))
        self.assertEqual([b.group for b in due], ["snooze"])
        self.mgr._snoozed.add(due[0], 0)
        pump(0.8)  # the next tick shows it again
        self.assertEqual([c.banner.group for c in self.mgr._cards][:1], ["snooze"])

    def test_park_takes_the_banner_away_without_opening_it(self):
        card = self.show("park")
        self.assertEqual(len(card.foot_targets), 2)  # Snooze · Park
        card.clicked_at(*centre(card.foot_targets[1][0]))  # "Park"
        pump(0.3)
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)
        self.assertEqual([b.group for b in self.parked], ["park"])

    def test_sign_in_notice_click_signs_in_instead_of_opening_a_page(self):
        from unittest import mock
        sign_in = mock.Mock()
        self.mgr.show("Google sign-in expired", "Click here to sign in again", URL, "signin", "app",
                      action=sign_in)
        pump(0.8)
        card = self.mgr._cards[0]
        card.clicked_at(self.popup_mac.BASE_W / 2, 32)  # the title
        pump(0.3)
        sign_in.assert_called_once_with()
        self.assertEqual(self.opened, [])
        self.assertNotIn(card, self.mgr._cards)

    def test_stack_of_four_and_a_more_bar(self):
        for i in range(6):
            self.mgr.show(f"T{i}", "B", URL, f"g{i}")
        pump(1.0)
        self.assertEqual((len(self.mgr._cards), len(self.mgr._waiting)), (4, 2))
        self.assertIsNotNone(self.mgr._bar)
        self.assertEqual(self.mgr._bar._label.stringValue(), "+2 more notifications")
        tops = [c.panel.frame().origin.y for c in self.mgr._cards]
        self.assertEqual(tops, sorted(tops, reverse=True))  # newest on top, the rest below it
        self.assertEqual(self.mgr._cards[0].banner.title, "T5")
        self.mgr._bar.clicked_at(*centre(self.mgr._bar.clear_target[0]))  # Clear all
        pump(0.3)
        self.assertEqual((len(self.mgr._cards), len(self.mgr._waiting), self.mgr._bar), (0, 0, None))

    def test_closes_by_itself_unless_the_pointer_is_on_it(self):
        card = self.show("timed", seconds=1)
        card.hover(True)
        pump(1.5)
        self.assertIn(card, self.mgr._cards)  # held open while hovered
        card.hover(False)
        pump(1.6)
        self.assertNotIn(card, self.mgr._cards)

    def test_a_nudge_shakes_once_and_leaves_an_orange_border(self):
        from gchat_notifier import popup
        card = self.show("nudge")
        card.hover(True)
        self.assertTrue(card.hovered)  # being read: the nudge clock waits
        card.hover(False)
        self.assertFalse(card.hovered)
        deadline = time.monotonic() + 3  # the slide-in also moves it: let it finish first
        while card.panel.alphaValue() < 0.9695 and time.monotonic() < deadline:  # last step: 0.97
            pump(0.1)
        place, seen = card._place, []

        def place_and_look(px, py):  # where macOS really put it, step by step
            place(px, py)
            seen.append(card.panel.frame().origin.x)

        card._place = place_and_look
        self.mgr._nudge(card)
        deadline = time.monotonic() + 3  # the shake's timers run slower on a busy CI machine
        while len(seen) < len(popup.SHAKE) and time.monotonic() < deadline:
            pump(0.1)
        # It shook, step by step, and came back to its place in the stack.
        self.assertEqual(seen, [card._x + dx for dx in popup.SHAKE])
        self.assertEqual(card.view.layer().borderWidth(), 2.0)  # the orange border
        self.mgr.clear_all()
        pump(0.3)

    def test_app_notices_have_the_bell_and_new_icons_reach_new_banners(self):
        from PIL import Image

        from gchat_notifier import config
        card = self.show("system", source="app")
        self.assertEqual(len(card.foot_targets), 1)  # Snooze only: the app's own notices are not parked
        texts = [v.stringValue() for v in card.view.subviews() if hasattr(v, "stringValue")]
        self.assertIn(config.DISPLAY_NAME.upper(), texts)
        self.assertIn("app", self.mgr._photos)
        before = self.mgr._photos["chat"]
        self.mgr.set_icons({**{k: Image.new("RGBA", (64, 64), (1, 2, 3, 255)) for k in ("chat", "mail", "calendar")},
                            "app": Image.new("RGBA", (64, 64))})
        pump(0.6)
        self.assertIsNot(self.mgr._photos["chat"], before)
        self.assertTrue(card.panel.isVisible())  # a banner already up keeps its icon and stays

    def test_long_text_grows_the_banner_up_to_three_lines(self):
        short = self.show("short")
        tall = self.show("tall", body="word " * 60)
        self.assertGreater(tall.height, short.height)
        self.assertLessEqual(tall.height, self.popup_mac.card_layout(1000)["height"])


if __name__ == "__main__":
    unittest.main()
