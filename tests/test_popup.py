import unittest
from unittest import mock

from gchat_notifier import popup
from gchat_notifier.popup import (Banner, SnoozeList, banner_label, focus_action, plan_stack,
                                   stack_positions)
from gchat_notifier.watcher import SeenIds, clip

BANNERS, TRAY = 200, 100  # thread ids: banner (Tk) thread, pystray thread of the same process


class PopupLayoutTests(unittest.TestCase):
    def test_stack_from_top_right_of_work_area(self):
        area = (0, 0, 1920, 1040)  # taskbar at the bottom
        self.assertEqual(stack_positions(area, [84, 100], width=360, margin=14, gap=10),
                         [(1546, 14), (1546, 108)])

    def test_respects_taskbar_on_top(self):
        area = (0, 48, 1920, 1080)
        self.assertEqual(stack_positions(area, [84], 360, 14, 10)[0], (1546, 62))

    def test_burst_builds_windows_only_for_visible_slots(self):
        new_on_top, keep, waiting = plan_stack(list("abcdef"), visible=["x", "y"], waiting=["z"])
        self.assertEqual(new_on_top, ["f", "e", "d", "c"])  # newest first, 4 windows
        self.assertEqual(keep, 0)
        self.assertEqual(waiting, ["b", "a", "x", "y", "z"])  # then older, newest first

    def test_single_arrival_pushes_oldest_visible_behind_the_bar(self):
        new_on_top, keep, waiting = plan_stack(["n"], visible=["a", "b", "c", "d"], waiting=[])
        self.assertEqual((new_on_top, keep, waiting), (["n"], 3, ["d"]))

    def test_waiting_list_is_capped(self):
        _, _, waiting = plan_stack([str(i) for i in range(300)], [], [], max_waiting=200)
        self.assertEqual(len(waiting), 200)
        self.assertEqual(waiting[0], "295")  # oldest are dropped

    def test_label_follows_source(self):
        self.assertEqual(banner_label(Banner("t", "b", "u", "mail:m1", "mail")), "GMAIL")
        self.assertEqual(banner_label(Banner("t", "b", "u", "spaces/A")), "GOOGLE CHAT")
        self.assertEqual(banner_label(Banner("t", "b", "u", "cal:e1", "calendar")), "GOOGLE CALENDAR")
        self.assertEqual(banner_label(Banner("t", "b", "u", "system", "app")), popup.DISPLAY_NAME.upper())  # its own notices


class FocusGuardTests(unittest.TestCase):
    def test_remembers_the_users_window(self):
        self.assertEqual(focus_action(11, 300, BANNERS, None), ("remember", 11))

    def test_hands_focus_back_when_a_banner_window_took_it(self):
        self.assertEqual(focus_action(22, BANNERS, BANNERS, 11), ("return", 11))

    def test_leaves_the_tray_menu_alone(self):
        # The tray menu runs in this process too; it must keep the focus Windows gives it.
        self.assertEqual(focus_action(33, TRAY, BANNERS, 11), ("remember", 33))

    def test_never_remembers_a_hidden_window(self):
        # e.g. the tray's message window, foreground while its menu is open
        self.assertIsNone(focus_action(44, TRAY, BANNERS, 11, fg_visible=False))

    def test_nothing_to_do(self):
        self.assertIsNone(focus_action(None, 0, BANNERS, 11))
        self.assertIsNone(focus_action(22, BANNERS, BANNERS, None))


class SnoozeTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b, self.c = (Banner(t, "", "u", group=g) for t, g in (("A", "s1"), ("B", "s2"), ("C", "s1")))

    def test_banners_come_back_when_due_earliest_first(self):
        snoozed = SnoozeList()
        snoozed.add(self.a, 300)
        snoozed.add(self.b, 100)
        snoozed.add(self.c, 900)
        self.assertEqual(snoozed.pop_due(50), [])
        self.assertEqual(snoozed.pop_due(300), [self.b, self.a])
        self.assertEqual(len(snoozed), 1)
        self.assertEqual(snoozed.pop_due(900), [self.c])

    def test_cleared_meanwhile_never_comes_back(self):
        snoozed = SnoozeList()
        for banner in (self.a, self.b, self.c):
            snoozed.add(banner, 100)
        snoozed.drop(lambda b: b.group == "s1")  # space read / reminder replaced
        self.assertEqual(snoozed.pop_due(100), [self.b])
        self.assertEqual(len(snoozed), 0)

    def test_arrival_time_is_kept_but_not_compared(self):
        first = Banner("T", "B", "u", at=100.0)
        self.assertEqual(first, Banner("T", "B", "u", at=200.0))
        self.assertEqual(first.at, 100.0)


class HeldBannerTests(unittest.TestCase):
    """Banners that may not show yet (presenting, alerts paused) wait and show once they may."""

    def setUp(self):
        self.chat, self.mail = Banner("C", "", "u", group="s1"), Banner("M", "", "u", group="m1", source="mail")
        self.meeting = Banner("Cal", "", "u", group="e1", source="calendar", while_presenting=True)

    def manager(self, paused=lambda b: False):
        mgr = popup.PopupManager.__new__(popup.PopupManager)  # no Tk thread: drive _drain by hand
        mgr.failed, mgr._queue, mgr._hold, mgr._nudge_every = False, popup.queue.Queue(), paused, 0
        mgr.scale, mgr._after = 1.0, mock.Mock()  # a nudge's shake steps are only scheduled
        mgr._snoozed, mgr._held, mgr._cards, mgr._bar = SnoozeList(), [], [], None
        mgr.guard_focus, mgr.root, mgr._add, mgr._clear_stack = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
        return mgr

    def tick(self, mgr, presenting):
        mgr._add.reset_mock()
        with mock.patch.object(popup, "quiet_now", return_value=presenting):
            mgr._drain()
        return mgr._add.call_args.args[0] if mgr._add.called else []

    def show(self, mgr, banner):
        mgr.show(banner.title, banner.body, banner.url, banner.group, banner.source,
                 while_presenting=banner.while_presenting)

    def card(self, banner, since=0.0):
        return mock.Mock(banner=banner, _closing=False, nudge_from=since, hovered=False)

    def test_a_banner_left_alone_is_nudged_once_per_interval(self):
        mgr = self.manager()
        mgr.configure(False, nudge_minutes=5)
        stays, closes_itself = self.card(self.chat), self.card(Banner("A", "", "u", "s2", seconds=10))
        closing = self.card(self.mail)
        closing._closing = True
        mgr._cards = [stays, closes_itself, closing]
        quiet = mock.Mock(return_value=False)
        for now in (299, 300, 301, 599, 600):
            mgr._nudge_left_alone(now, quiet)
        self.assertEqual(stays.mark_left_alone.call_count, 2)  # at 5 and 10 minutes, not in between
        closes_itself.mark_left_alone.assert_not_called()  # it goes away by itself
        closing.mark_left_alone.assert_not_called()

    def test_no_nudge_while_presenting_paused_or_turned_off(self):
        mgr = self.manager()
        mgr.configure(False, nudge_minutes=5)
        card = self.card(self.chat)
        mgr._cards = [card]
        mgr._nudge_left_alone(300, lambda b: True)  # presenting: this one is skipped,
        mgr._nudge_left_alone(301, lambda b: False)  # not saved up for when it ends
        card.mark_left_alone.assert_not_called()
        mgr._nudge_left_alone(600, lambda b: False)
        card.mark_left_alone.assert_called_once()
        mgr.configure(False, nudge_minutes=0)
        mgr._nudge_left_alone(10_000, lambda b: False)
        card.mark_left_alone.assert_called_once()

    def test_no_nudge_for_the_apps_own_notices_or_one_being_read(self):
        mgr = self.manager()
        mgr.configure(False, nudge_minutes=5)
        notice = self.card(Banner("You have the latest version", "", "u", "update", "app"))
        read = self.card(self.chat)
        read.hovered = True  # the pointer rests on it
        mgr._cards = [notice, read]
        mgr._nudge_left_alone(300, lambda b: False)
        notice.mark_left_alone.assert_not_called()
        read.mark_left_alone.assert_not_called()
        read.hovered = False  # pointer gone: a full interval from then
        mgr._nudge_left_alone(599, lambda b: False)
        read.mark_left_alone.assert_not_called()
        mgr._nudge_left_alone(600, lambda b: False)
        read.mark_left_alone.assert_called_once()

    def test_drain_nudges_only_when_not_presenting(self):
        mgr = self.manager()
        mgr.configure(False, nudge_minutes=1)
        card = self.card(self.meeting, since=popup.time.time() - 120)  # may show while presenting,
        mgr._cards = [card]
        self.tick(mgr, presenting=True)
        card.mark_left_alone.assert_not_called()  # but never shakes on a shared screen
        card.nudge_from -= 120
        self.tick(mgr, presenting=False)
        card.mark_left_alone.assert_called_once()

    def test_a_nudge_shakes_through_the_place_hook_and_ends_where_it_was(self):
        mgr = self.manager()
        mgr.scale, mgr._after = 2.0, lambda ms, fn: fn()  # run each step at once
        card = mock.Mock(_gone=False, _closing=False, _x=100, _y=20)
        mgr._nudge(card)
        card.mark_left_alone.assert_called_once_with()
        xs = [c.args[0] for c in card._place.call_args_list]
        self.assertEqual(xs, [100 + 2 * dx for dx in popup.SHAKE])  # screen pixels
        self.assertEqual(xs[-1], 100)
        card._closing = True  # closed mid-shake: the rest of the steps do nothing
        card._place.reset_mock()
        mgr._nudge(card)
        card._place.assert_not_called()

    def test_click_runs_the_banners_own_action_instead_of_opening_it(self):
        mgr = self.manager()
        mgr._on_click, mgr._clear = mock.Mock(), mock.Mock()
        sign_in = mock.Mock()
        mgr._clicked(mock.Mock(banner=Banner("Google sign-in expired", "", "u", "signin", "app", action=sign_in)))
        sign_in.assert_called_once_with()
        mgr._on_click.assert_not_called()
        mgr._clear.assert_called_once()  # and it goes, like any clicked banner
        mgr._clicked(mock.Mock(banner=self.chat))
        mgr._on_click.assert_called_once_with("u")

    def test_show_queues_every_banner_with_its_settings(self):
        mgr = self.manager()
        mgr._queue = mock.Mock()
        self.assertTrue(mgr.show("T", "B", "u", "g", "chat"))
        self.assertTrue(mgr.show("T", "B", "u", "g", "calendar", seconds=30, while_presenting=True))
        banner = mgr._queue.put.call_args.args[0][1]
        self.assertEqual((banner.seconds, banner.while_presenting), (30, True))
        self.assertEqual(mgr._queue.put.call_count, 2)

    def test_waits_while_presenting_then_shows_oldest_first(self):
        mgr = self.manager()
        for banner in (self.chat, self.meeting):
            self.show(mgr, banner)
        self.assertEqual(self.tick(mgr, True), [self.meeting])  # that kind may show while presenting
        self.show(mgr, self.mail)
        self.assertEqual(self.tick(mgr, True), [])
        self.assertEqual(self.tick(mgr, False), [self.chat, self.mail])  # stopped presenting
        self.assertEqual(mgr._held, [])

    def test_a_show_queued_before_a_clear_still_waits(self):
        mgr = self.manager()
        self.show(mgr, self.chat)
        self.show(mgr, self.mail)
        mgr.clear_group("m1")  # same tick: the mail was read
        self.assertEqual(self.tick(mgr, True), [])
        self.assertEqual(self.tick(mgr, False), [self.chat])

    def test_read_meanwhile_never_shows(self):
        mgr = self.manager()
        self.show(mgr, self.chat)
        self.tick(mgr, True)
        mgr.clear_group("s1")
        self.assertEqual(self.tick(mgr, False), [])

    def test_snooze_ending_while_presenting_shows_when_it_ends(self):
        mgr = self.manager()
        mgr._snoozed.add(self.chat, 0)
        self.assertEqual(self.tick(mgr, True), [])
        self.assertEqual(self.tick(mgr, False), [self.chat])  # next tick, not a minute later

    def test_paused_ones_keep_waiting_after_presenting(self):
        mgr = self.manager(paused=lambda b: b.source == "mail")
        mgr._held = [self.chat, self.mail]
        self.assertEqual(self.tick(mgr, False), [self.chat])
        self.assertEqual(mgr._held, [self.mail])

    def test_presenting_is_not_asked_when_nothing_waits(self):
        presenting = mock.Mock(return_value=True)
        self.assertEqual(popup.split_held([self.meeting], lambda b: not b.while_presenting and presenting()),
                         ([self.meeting], []))
        presenting.assert_not_called()

    def test_waiting_list_is_capped_keeping_the_newest(self):
        many = [Banner(str(i), "", "u") for i in range(popup.MAX_WAITING + 5)]
        self.assertEqual(popup.split_held(many, lambda b: True), ([], many[5:]))

    def test_a_meeting_reminder_shown_late_says_so(self):
        mgr = self.manager()
        late = Banner("In 10 min: Standup", "10:00", "u", group="cal:e1", source="calendar", starts_at=1000.0)
        mgr._held = [late, self.chat]
        with mock.patch.object(popup.time, "time", return_value=1000.0 + 5 * 60):
            shown = self.tick(mgr, False)
        self.assertEqual([b.title for b in shown], ["Started 5 min ago: Standup", "C"])

    def test_meeting_lead(self):
        from gchat_notifier.watcher import meeting_lead
        for minutes, text in ((10, "In 10 min"), (2, "In 2 min"), (1, "Starting now"), (0, "Starting now"),
                              (-1, "Starting now"), (-5, "Started 5 min ago")):
            with self.subTest(minutes=minutes):
                self.assertEqual(meeting_lead(1000.0 + minutes * 60, 1000.0), text)
        plain = Banner("Hi: there", "", "u")  # not a meeting reminder: left as it is
        self.assertIs(popup.with_current_lead(plain, 0), plain)

    def test_new_icons_reach_the_tk_thread(self):
        mgr = self.manager()
        mgr._set_photos = mock.Mock()
        mgr.set_icons({"chat": "img"})
        self.tick(mgr, False)
        mgr._set_photos.assert_called_once_with({"chat": "img"})

    def test_a_failing_check_shows_the_banners(self):
        mgr = self.manager(paused=mock.Mock(side_effect=RuntimeError))
        self.show(mgr, self.chat)
        with self.assertLogs(popup.log, "ERROR"):
            self.assertEqual(self.tick(mgr, True), [self.chat])


class SharedHelperTests(unittest.TestCase):
    def test_clip(self):
        self.assertEqual(clip("a  b\n c", 10), "a b c")
        self.assertEqual(clip("x" * 20, 10), "x" * 9 + "…")
        self.assertEqual(clip(None), "")

    def test_seen_ids_forget_and_eviction_stay_consistent(self):
        seen = SeenIds(maxlen=3)
        self.assertTrue(seen.add("a"))
        self.assertFalse(seen.add("a"))
        seen.forget("a")
        self.assertTrue(seen.add("a"))  # retry after forget
        self.assertEqual(len(seen), 1)  # no duplicate entry left behind
        for item in "bcd":
            seen.add(item)
        self.assertEqual(len(seen), 3)
        self.assertNotIn("a", seen)  # oldest evicted
        self.assertTrue(seen.add("a"))


if __name__ == "__main__":
    unittest.main()
