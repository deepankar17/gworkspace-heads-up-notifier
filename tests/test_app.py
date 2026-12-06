import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gchat_notifier import app as app_mod
from gchat_notifier.chat_client import ApiError
from gchat_notifier.config import DEFAULTS
from gchat_notifier.watcher import Alert, PollResult


def alert(i, space="spaces/A"):
    return Alert(source="chat", group=space, title=f"T{i}", body=f"B{i}",
                 url="https://chat.google.com/room/A", message=f"{space}/messages/{i}")


def mail_alert(mid="m1"):
    return Alert(source="mail", group=f"mail:{mid}", title="Priya", body="Subj",
                 url="https://mail.google.com/x", message=f"mail:{mid}")


_KEEP_ALIVE: list = []


class FakeWatcher:
    def __init__(self, result=None, error=None, on_poll=None):
        self.result, self.error, self.on_poll = result or PollResult(), error, on_poll
        self.unread_count = 2
        self.space_count = 2
        self.read = set()  # spaces read in Chat, for check_read
        self.reachable = True
        self.asked = []

    def check_read(self, spaces):
        self.asked.append(list(spaces))
        return ([sp for sp in spaces if sp in self.read], True) if self.reachable else ([], False)

    def poll(self):
        if self.on_poll:
            self.on_poll()
        if self.error:
            raise self.error
        return self.result


class AppTests(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(app_mod.osutil, "foreground_matches", return_value=False),
            mock.patch.object(app_mod.auth, "sign_out"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        cfg = dict(DEFAULTS)
        cfg["popup_position"] = "windows"  # no Tk thread in unit tests
        self.app = app_mod.App(cfg)
        # pystray names its window class after id(icon) and never unregisters it: keep every
        # App alive so a new one can never reuse a freed id ("Class already exists").
        _KEEP_ALIVE.append(self.app)
        self.app.toaster = mock.Mock()

    def run_poll(self, watcher):
        self.app.watcher = watcher
        return self.app._poll_once(watcher, 15.0)

    def test_menu_builds_with_live_status(self):
        self.app.status = "Watching 3 spaces"
        texts = [item.text for item in self.app._menu().items if item.text]
        self.assertIn("Watching 3 spaces", texts)
        self.assertIn("Open Google Chat", texts)

    def test_about_item_opens_settings_at_its_about_tab(self):
        about = next(i for i in self.app._menu().items if i.text == "About…")
        with mock.patch.object(self.app, "_spawn_window") as spawn:
            about(self.app.icon)
        spawn.assert_called_once_with("--about", self.app.wake.set)  # applies what was saved there, like Settings

    def test_email_sign_in_item_follows_flag_not_wording(self):
        def visible_texts():
            return [i.text for i in self.app._menu().items if i.visible]
        self.app.sources["mail"].note = "Email alerts need one more sign-in"
        self.assertNotIn("Turn on email alerts (sign in)…", visible_texts())
        self.app.sources["mail"].needs_signin = True
        self.assertIn("Turn on email alerts (sign in)…", visible_texts())

    def test_clear_banners_item_shown_whenever_banners_are_on(self):
        def visible_texts():
            return [i.text for i in self.app._menu().items if i.visible]
        self.assertNotIn("Clear banners", visible_texts())  # Windows pop-ups mode
        self.app.popups = mock.Mock(count=0)
        self.assertIn("Clear banners", visible_texts())

    def test_gmail_throttling_backs_off_gmail_only(self):
        self.app.mail = mock.Mock(unread_count=0)
        self.app.mail.poll.return_value = PollResult(error=ApiError(429, "RATE", retry_after=60))
        with mock.patch.object(app_mod.time, "time", return_value=1000.0):
            self.assertEqual(self.run_poll(FakeWatcher()), 15.0)  # Chat keeps its pace
            self.assertEqual(self.app.sources["mail"].next_at, 1060.0)
            self.app.mail.poll.reset_mock()
            self.run_poll(FakeWatcher())
            self.app.mail.poll.assert_not_called()  # Gmail waits out its back-off
        with mock.patch.object(app_mod.time, "time", return_value=1061.0):
            self.app.mail.poll.side_effect = ApiError(503, "UNAVAILABLE")  # list call failing
            self.run_poll(FakeWatcher())
        self.assertEqual(self.app.sources["mail"].delay, 120.0)
        self.assertIsNotNone(self.app.mail)  # transient: email alerts stay on

    def test_chat_failure_does_not_stop_meeting_reminders(self):
        reminder = Alert(source="calendar", group="cal:e1", title="In 10 min: Standup", body="10:00",
                         url="https://meet.google.com/x", message="cal:e1#10")
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.return_value = PollResult(alerts=[reminder])
        for error in (ApiError(503, "UNAVAILABLE"), ApiError(403, "Chat API disabled")):
            with self.subTest(status=error.status):
                self.app.toaster.reset_mock()
                self.run_poll(FakeWatcher(error=error))
                self.assertEqual([c.args[0] for c in self.app.toaster.show.call_args_list], ["In 10 min: Standup"])
                self.assertEqual(self.app.state, "error")

    def test_poller_wakes_for_the_next_reminder_during_a_long_back_off(self):
        self.app.watcher = FakeWatcher(error=ApiError(503, "UNAVAILABLE"))
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.return_value = PollResult()
        self.app.calendar.next_due.return_value = 42.0
        self.assertEqual(self.app._tick(200.0), 42.0)  # not the 300 s Chat back-off

    def test_rate_limited_calendar_stays_on(self):
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.side_effect = ApiError(403, "Rate Limit Exceeded", reason="rateLimitExceeded")
        self.run_poll(FakeWatcher())
        self.assertIsNotNone(self.app.calendar)

    def test_sign_out_clears_banners(self):
        self.app.popups = mock.Mock(count=0)
        self.app._sign_out()
        self.app.popups.clear_all.assert_called_once()

    def test_only_refusals_turn_a_source_off(self):
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.side_effect = ApiError(404, "Not Found")
        with mock.patch.object(app_mod.time, "time", return_value=1000.0):
            self.run_poll(FakeWatcher())
        self.assertIsNotNone(self.app.calendar)  # backed off, still on
        self.assertGreater(self.app.sources["calendar"].next_at, 1000.0)

    def test_unexpected_source_error_backs_off_instead_of_logging_every_poll(self):
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.side_effect = KeyError("start")
        with mock.patch.object(app_mod.time, "time", return_value=1000.0), \
             self.assertLogs("gchat_notifier.app", "ERROR"):
            self.run_poll(FakeWatcher())
        with mock.patch.object(app_mod.time, "time", return_value=1001.0):
            self.app.calendar.poll.reset_mock()
            self.run_poll(FakeWatcher())
        self.app.calendar.poll.assert_not_called()

    def test_pause_quiets_chat_and_email_but_not_meeting_reminders(self):
        reminder = Alert(source="calendar", group="cal:e1", title="In 10 min: Standup", body="10:00",
                         url="https://meet.google.com/x", message="cal:e1#10")
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.return_value = PollResult(alerts=[reminder])
        self.app._pause()
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.assertEqual([c.args[0] for c in self.app.toaster.show.call_args_list], ["In 10 min: Standup"])

    def test_chat_alerts_shown_before_slow_sources_are_asked(self):
        order = []
        self.app.toaster.show.side_effect = lambda *a, **k: order.append(("show", a[0]))
        self.app.mail = mock.Mock(unread_count=0)
        self.app.mail.poll.side_effect = lambda: order.append(("gmail",)) or PollResult()
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.assertEqual(order, [("show", "T1"), ("gmail",)])

    def test_alerts_delivered_and_count_shown(self):
        delay = self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)], cleared=["spaces/B"])))
        self.assertEqual(delay, 15.0)
        self.app.toaster.show.assert_called_once()
        self.app.toaster.clear_group.assert_called_once_with("spaces/B")
        self.assertEqual((self.app.state, self.app.unread), ("ok", 2))
        self.assertIn("2 unread", self.app.icon.title)

    def test_icon_image_redrawn_only_when_it_changes(self):
        with mock.patch.object(app_mod.icons, "render", wraps=app_mod.icons.render) as render:
            self.run_poll(FakeWatcher())
            self.app._set("ok", "Watching 2 spaces · checked 10:01")  # only the time moved
            self.app._set("ok", "Watching 2 spaces · checked 10:02")
        self.assertEqual(render.call_count, 1)
        self.assertEqual(self.app.status, "Watching 2 spaces · checked 10:02")

    def test_top_right_banner_files_windows_toast_silently(self):
        self.app.popups = mock.Mock(count=0)
        self.app.popups.show.return_value = True
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.app.popups.show.assert_called_once_with("T1", "B1", "https://chat.google.com/room/A",
                                                     "spaces/A", "chat", seconds=0, while_presenting=False,
                                                     starts_at=0, action=None)
        kwargs = self.app.toaster.show.call_args.kwargs
        self.assertEqual((kwargs["popup"], kwargs["sound"]), (False, False))

    def test_each_kind_of_alert_gets_its_own_banner_settings(self):
        self.app.popups = mock.Mock(count=0)
        self.app.cfg["banner_seconds"] = {"chat_dm": 0, "chat": 20, "mail": 8, "calendar": 0}
        self.app.cfg["show_while_presenting"] = {"chat_dm": False, "chat": False, "mail": False, "calendar": True}
        dm = Alert(source="chat", group="spaces/D", title="Dee", body="hi", url="https://chat.google.com/dm/D",
                   message="spaces/D/messages/1", kind="chat_dm")
        meeting = Alert(source="calendar", group="cal:e1", title="In 10 min: Standup", body="10:00",
                        url="https://meet.google.com/x", message="cal:e1#10", starts_at=1000.0)
        self.run_poll(FakeWatcher(PollResult(alerts=[dm, alert(2), mail_alert(), meeting])))
        sent = {c.args[0]: c.kwargs for c in self.app.popups.show.call_args_list}
        self.assertEqual(sent["In 10 min: Standup"].pop("starts_at"), 1000.0)  # the title can be refreshed
        for kw in sent.values():
            kw.pop("starts_at", None)
            self.assertIsNone(kw.pop("action"))  # alerts open their page; only the app's notices act
        self.assertEqual(sent["Dee"], {"seconds": 0, "while_presenting": False})  # DMs stay
        self.assertEqual(sent["T2"], {"seconds": 20, "while_presenting": False})  # spaces close after 20 s
        self.assertEqual(sent["Priya"], {"seconds": 8, "while_presenting": False})
        self.assertEqual(sent["In 10 min: Standup"], {"seconds": 0, "while_presenting": True})

    def test_banners_keep_every_alert_and_clear_read_spaces(self):
        self.app.popups = mock.Mock(count=0)
        self.app.popups.show.return_value = True
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(i) for i in range(7)], cleared=["spaces/B"])))
        self.assertEqual(self.app.popups.show.call_count, 7)
        self.app.popups.clear_group.assert_called_once_with("spaces/B")

    def test_with_banners_the_windows_toast_is_filed_silently(self):
        self.app.popups = mock.Mock(count=0)
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.assertFalse(self.app.toaster.show.call_args.kwargs["popup"])

    def test_email_alerts_join_chat_and_count(self):
        self.app.mail = mock.Mock(unread_count=3)
        self.app.mail.poll.return_value = PollResult(alerts=[mail_alert()], cleared=["mail:old"])
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.assertEqual([c.args[0] for c in self.app.toaster.show.call_args_list], ["T1", "Priya"])
        self.app.toaster.clear_group.assert_called_once_with("mail:old")
        self.assertEqual(self.app.unread, 5)
        self.assertIn("+ Inbox", self.app.status)

    def test_focus_filter_is_per_source(self):
        self.app.mail = mock.Mock(unread_count=0)
        self.app.mail.poll.return_value = PollResult(alerts=[mail_alert()])
        self.app._gmail_regex = "GMAIL-RX"
        chat_rx = self.app.cfg["chat_window_title_regex"]
        with mock.patch.object(app_mod.osutil, "foreground_matches", side_effect=lambda rx: rx == chat_rx):
            self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))  # Chat window active
        self.assertEqual([c.args[0] for c in self.app.toaster.show.call_args_list], ["Priya"])
        self.app.toaster.reset_mock()
        self.app.mail.poll.return_value = PollResult(alerts=[mail_alert("m2")])
        with mock.patch.object(app_mod.osutil, "foreground_matches", side_effect=lambda rx: rx == "GMAIL-RX"):
            self.run_poll(FakeWatcher(PollResult(alerts=[alert(2)])))  # Gmail window active
        self.assertEqual([c.args[0] for c in self.app.toaster.show.call_args_list], ["T2"])

    def test_gmail_refusal_turns_off_email_only(self):
        self.app.mail = mock.Mock()
        self.app.mail.poll.side_effect = ApiError(403, "Gmail API has not been used")
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.assertIsNone(self.app.mail)
        self.assertIn("403", self.app.sources["mail"].note)
        self.assertFalse(self.app.sources["mail"].needs_signin)
        self.assertEqual(self.app.state, "ok")
        self.app.toaster.show.assert_called_once()

    def test_flood_shows_last_four_plus_summary(self):
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(i) for i in range(7)])))
        titles = [c.args[0] for c in self.app.toaster.show.call_args_list]
        self.assertEqual(titles, ["T3", "T4", "T5", "T6", "3 more new alerts"])

    def test_paused_or_chat_focused_means_no_toasts(self):
        self.app._pause()
        self.run_poll(FakeWatcher(PollResult(alerts=[alert(1)])))
        self.app.toaster.show.assert_not_called()
        self.app._resume()
        with mock.patch.object(app_mod.osutil, "foreground_matches", return_value=True):
            self.run_poll(FakeWatcher(PollResult(alerts=[alert(2)])))
        self.app.toaster.show.assert_not_called()

    def test_pause_holds_chat_and_mail_banners_not_calendar(self):
        chat, mail, cal = (mock.Mock(source=s, group="g") for s in ("chat", "mail", "calendar"))
        notice = mock.Mock(source="app", group="system")  # "sign in again" must not wait an hour
        self.assertFalse(any(self.app._holds_banner(b) for b in (chat, mail, cal, notice)))
        self.app._pause()
        self.assertEqual([self.app._holds_banner(b) for b in (chat, mail, cal, notice)], [True, True, False, False])

    def in_front(self, regex_key="chat_window_title_regex"):
        rx = lambda: self.app.cfg[regex_key] if regex_key in self.app.cfg else self.app._gmail_regex
        return mock.patch.object(app_mod.osutil, "foreground_matches", side_effect=lambda r: r == rx())

    def at(self, t):
        return mock.patch.object(app_mod.time, "time", return_value=t)

    def shown(self):
        return [c.args[0] for c in self.app.toaster.show.call_args_list]

    def hold(self, *alerts):
        watcher = FakeWatcher(PollResult(alerts=list(alerts)))
        with self.in_front(), self.at(1000.0):
            self.run_poll(watcher)
        watcher.result = PollResult()
        return watcher

    def test_chat_window_in_front_holds_the_alert_then_shows_it_if_still_unread(self):
        watcher = self.hold(alert(1))
        self.assertEqual(self.shown(), [])  # held, not dropped
        with self.in_front(), self.at(1000.0 + app_mod.HOLD_SECONDS):
            self.run_poll(watcher)  # Chat still in front, but that space is still unread
        self.assertEqual(self.shown(), ["T1"])
        self.assertEqual(self.app._held, [])

    def test_held_alert_read_in_chat_never_shows_and_one_check_per_space(self):
        watcher = self.hold(alert(1), alert(2), alert(3, space="spaces/B"))
        watcher.read = {"spaces/A"}
        with self.at(1100.0):
            self.run_poll(watcher)
        self.assertEqual(watcher.asked, [["spaces/A", "spaces/B"]])  # one check per space
        self.assertEqual(self.shown(), ["T3"])
        self.app.toaster.clear_group.assert_any_call("spaces/A")
        self.assertEqual(self.app._held, [])

    def test_held_alert_waits_for_its_time_and_a_cleared_space_drops_it(self):
        watcher = self.hold(alert(1), alert(2, space="spaces/B"))
        watcher.result = PollResult(cleared=["spaces/A"])  # space A read meanwhile
        with self.at(1005.0):
            self.run_poll(watcher)  # too early for B's check
        self.assertEqual(watcher.asked, [])
        self.assertEqual([h[2].group for h in self.app._held], ["spaces/B"])
        watcher.result = PollResult()
        with self.at(1100.0):
            self.run_poll(watcher)
        self.assertEqual(self.shown(), ["T2"])

    def test_unreachable_read_check_retries_at_poll_pace_then_shows(self):
        watcher = self.hold(alert(1))
        watcher.reachable = False
        due = 1000.0 + app_mod.HOLD_SECONDS
        with self.at(due):
            self.run_poll(watcher)
            self.assertEqual(self.app._tick(15.0), 15.0)  # not a 1-second loop
        self.assertEqual(self.shown(), [])
        with self.at(1000.0 + app_mod.HOLD_GIVE_UP_SECONDS):
            self.run_poll(watcher)
        self.assertEqual(self.shown(), ["T1"])

    def test_no_read_check_while_paused_or_while_chat_fails(self):
        watcher = self.hold(alert(1))
        watcher.error = ApiError(503, "UNAVAILABLE")
        with self.at(1100.0):
            self.run_poll(watcher)
            self.assertGreater(self.app._tick(15.0), 1.0)  # follows Chat's back-off, no 1 s loop
        self.assertEqual(watcher.asked, [])  # Chat failing: keep holding, ask nothing
        self.app._held = [(1100.0, 1000.0, h[2]) for h in self.app._held]  # due again
        watcher.error = None
        self.app._pause()
        with self.at(1100.0):
            self.run_poll(watcher)
        self.assertEqual((watcher.asked, self.shown(), self.app._held), ([], [], []))

    def test_poller_wakes_for_a_held_alert(self):
        self.app.watcher = FakeWatcher(PollResult(alerts=[alert(1)]))
        with self.in_front(), self.at(1000.0):
            self.assertEqual(self.app._tick(60.0), app_mod.HOLD_SECONDS)

    def test_gmail_in_front_still_drops_email_alerts(self):
        with self.in_front("gmail"):
            self.run_poll(FakeWatcher(PollResult(alerts=[mail_alert()])))
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.app._held, [])

    def test_sign_out_during_poll_drops_its_alerts(self):
        watcher = FakeWatcher(PollResult(alerts=[alert(1)]), on_poll=self.app._sign_out)
        self.run_poll(watcher)
        self.app.toaster.show.assert_not_called()
        self.assertEqual(self.app.state, "signin")
        self.assertIsNone(self.app.watcher)

    def expire(self, t=1000.0):
        with self.at(t):
            self.run_poll(FakeWatcher(error=ApiError(401, "UNAUTHENTICATED")))

    def reconnect(self):
        self.app._parked_chat = None  # the fake watcher kept for a reconnect has no account
        self.connect([])

    def banner(self):
        """The last banner shown: (title, body, url, group, source) and its click action."""
        call = self.app.popups.show.call_args
        return call.args[:5], call.kwargs["action"]

    def test_expired_sign_in_asks_once_an_hour(self):
        self.expire(1000.0)
        self.expire(1060.0)  # the next check a minute later: not again
        self.assertEqual(self.app.state, "signin")
        self.assertEqual(self.app.toaster.show.call_count, 1)
        title, body, uri = self.app.toaster.show.call_args.args[:3]
        self.assertEqual(title, "Google sign-in expired")
        self.assertIn("Sign in…", body)  # a toast's click can only open a page: it says where to go
        self.assertEqual(uri, app_mod.launcher.build_launch_uri(app_mod.launcher.CHAT_HOME))
        self.expire(1000.0 + app_mod.SIGNIN_REMIND - 1)
        self.assertEqual(self.app.toaster.show.call_count, 1)
        self.app.toaster.clear_group.reset_mock()
        self.expire(1000.0 + app_mod.SIGNIN_REMIND)  # missed or closed: it comes back
        self.assertEqual(self.app.toaster.show.call_count, 2)
        self.app.toaster.clear_group.assert_called_with(app_mod.SIGNIN_GROUP)  # replaces the last one

    def test_signing_in_again_takes_it_away_and_a_later_expiry_tells_you_at_once(self):
        self.reconnect()
        self.app.toaster.clear_group.assert_not_called()  # nothing to take away: no extra Windows call
        self.expire(1000.0)
        self.app.toaster.clear_group.reset_mock()
        self.reconnect()
        self.app.toaster.clear_group.assert_called_once_with(app_mod.SIGNIN_GROUP)
        self.expire(1060.0)
        self.assertEqual(self.app.toaster.show.call_count, 2)

    def test_click_on_the_sign_in_banner_signs_in(self):
        self.app.popups = mock.Mock(count=0)
        with self.assertLogs(app_mod.log, "WARNING") as logged:
            self.expire()
        self.assertIn("sign-in needed: Google sign-in expired", logged.output[0])
        (_title, body, url, group, source), action = self.banner()
        self.assertEqual((body, url, group, source),
                         ("Click here to sign in again", app_mod.launcher.CHAT_HOME, app_mod.SIGNIN_GROUP, "app"))
        self.assertEqual(action, self.app._start_sign_in)

    def test_no_client_file_banner_opens_settings(self):
        self.app.popups = mock.Mock(count=0)
        self.app._settings_offered = True  # Settings already opened once on this first run
        with mock.patch.object(app_mod.auth, "load_credentials", return_value=None),              mock.patch.object(app_mod, "CLIENT_SECRET_FILE", Path(tempfile.gettempdir()) / "no-such-client.json"):
            self.assertFalse(self.app._connect())
        (_title, body, *_), action = self.banner()
        self.assertEqual((body, action), ("Click here to open Settings", self.app._open_settings))

    def test_without_banners_or_toasts_it_is_still_logged_once_an_hour(self):
        self.app.toaster = None
        with self.assertLogs(app_mod.log, "WARNING"):
            self.expire(1000.0)
        with self.assertNoLogs(app_mod.log, "WARNING"):
            self.expire(1060.0)

    def test_sign_out_in_progress_does_not_sign_straight_back_in(self):
        removed = app_mod.threading.Event()
        with mock.patch.object(app_mod.auth, "sign_out", side_effect=lambda: removed.wait(5)), \
             mock.patch.object(app_mod.auth, "load_credentials") as load:
            self.app._sign_out()  # the token is still on disk while it is revoked
            self.assertFalse(self.app._connect())
            load.assert_not_called()
            removed.set()
            self.app._signing_out.join(5)

    def test_no_reminder_while_signing_in_or_after_signing_out(self):
        self.app._set("signin", "Waiting for sign-in in Chrome…")
        with self.app._signin_lock:  # the sign-in page is open in Chrome
            self.expire(1000.0)
        self.assertEqual(self.app.status, "Waiting for sign-in in Chrome…")  # not "expired" meanwhile
        self.app.toaster.show.assert_not_called()
        self.app._sign_out()  # on purpose: not "expired"
        self.expire(1000.0 + 10 * app_mod.SIGNIN_REMIND)
        self.app.toaster.show.assert_not_called()
        self.reconnect()  # signed in again, here or in Settings: a later expiry alerts again
        self.expire(1000.0 + 11 * app_mod.SIGNIN_REMIND)
        self.assertEqual(self.app.toaster.show.call_count, 1)

    # ---------------------------------------------------------------- new versions

    def newer(self, version="9.0.0"):
        return app_mod.update.Release(version, app_mod.update.release_page(version), "https://x", "ab" * 32)

    def click(self, action, installable=False):
        """Run a banner's action; returns the browser and the one-click update it may have started."""
        with mock.patch.object(app_mod.update, "can_install", return_value=installable), \
             mock.patch.object(app_mod.osutil, "open_in_browser") as browse, \
             mock.patch.object(self.app, "_start_update") as start:
            action()
        return browse, start

    def check(self, asked=False, release=None, error=None, installable=False):
        self.app.popups = self.app.popups or mock.Mock(count=0)
        latest = mock.Mock(side_effect=error) if error else mock.Mock(return_value=release or self.newer())
        with mock.patch.object(app_mod.update, "latest", latest), \
             mock.patch.object(app_mod.update, "can_install", return_value=installable), \
             mock.patch.object(app_mod.osutil, "run_on_ui"):
            self.app._check_for_update(asked)

    def test_a_newer_version_is_offered_once_and_its_click_opens_the_release_page(self):
        self.check()
        self.check()  # the daily check finds the same version: not again
        self.assertEqual(self.app.popups.show.call_count, 1)
        (title, body, _url, group, source), action = self.banner()
        self.assertEqual((title, body, group, source),
                         ("Version 9.0.0 is available", "Click here to download it", app_mod.UPDATE_GROUP, "app"))
        self.click(action)[0].assert_called_once_with(app_mod.update.release_page("9.0.0"))
        self.assertEqual(self.app._update.version, "9.0.0")  # the tray item now offers it
        self.check(release=self.newer("9.1.0"))  # an even newer one: told again
        self.assertEqual(self.app.popups.show.call_count, 2)

    def test_installed_copy_updates_in_one_click(self):
        self.check(installable=True)
        (_title, body, *_), action = self.banner()
        self.assertEqual(body, "Click here to update. Your settings and sign-in stay.")
        self.click(action, installable=True)[1].assert_called_once_with(self.app._update)

    def test_nothing_new_is_said_only_when_asked(self):
        current = self.newer(app_mod.__version__)
        self.check(release=current)
        self.check(error=app_mod.update.UpdateError("GitHub returned 503"))
        self.app.popups.show.assert_not_called()  # the daily check stays quiet
        self.check(asked=True, release=current)
        self.assertEqual(self.banner()[0][:2], ("You have the latest version", f"Version {app_mod.__version__}"))
        self.check(asked=True, error=app_mod.update.UpdateError("GitHub returned 503"))
        self.assertEqual(self.banner()[0][:2], ("Could not check for updates", "GitHub returned 503. Please try again later."))

    def test_tray_item_checks_then_updates(self):
        self.app._update_menu()
        self.assertTrue(self.app._check_update_now.is_set())  # nothing known yet: check now
        self.app._update = self.newer()
        self.click(self.app._update_menu, installable=True)[1].assert_called_once_with(self.app._update)
        self.click(self.app._update_menu)[0].assert_called_once_with(self.app._update.page)

    @unittest.skipUnless(sys.platform == "win32", "the Windows installer")
    def test_update_downloads_checks_and_starts_the_installer_keeping_start_at_sign_in(self):
        from gchat_notifier import install
        self.app.popups = mock.Mock(count=0)
        setup = Path(tempfile.gettempdir()) / "Setup.exe"
        with tempfile.TemporaryDirectory() as tmp:
            startup = Path(tmp) / "startup.lnk"
            with mock.patch.object(app_mod.update, "download", return_value=setup) as download, \
                 mock.patch.object(app_mod.update, "run_installer") as run, \
                 mock.patch.object(install, "STARTUP_LNK", startup):
                self.app._install_update(self.newer())
                startup.write_text("")
                self.app._install_update(self.newer())
        download.assert_called_with(self.newer())
        self.assertEqual([c.kwargs["startup"] for c in run.call_args_list], [False, True])
        self.assertEqual(self.banner()[0][0], "Updating to version 9.0.0")
        self.assertFalse(self.app._updating.locked())

    def test_failed_update_says_why_and_offers_the_page(self):
        self.app.popups = mock.Mock(count=0)
        with mock.patch.object(app_mod.update, "download",
                               side_effect=app_mod.update.UpdateError("The download did not match GitHub's checksum")), \
             mock.patch.object(app_mod.update, "run_installer") as run, self.assertLogs(app_mod.log, "WARNING"):
            self.app._install_update(self.newer())
        run.assert_not_called()
        (title, body, *_), action = self.banner()
        self.assertEqual((title, body), ("The update did not work", "The download did not match GitHub's checksum. "
                                         "Click here to download it yourself."))
        self.click(action)[0].assert_called_once_with(self.newer().page)

    def test_unforeseen_or_os_errors_never_leave_updating_up(self):
        self.app.popups = mock.Mock(count=0)
        for error in (ValueError("odd"), PermissionError(13, "Access is denied")):
            with mock.patch.object(app_mod.update, "download", side_effect=error), \
                 self.assertLogs(app_mod.update.log, "ERROR"):  # the whole traceback, where it is put in words
                self.app._install_update(self.newer())
            self.assertEqual(self.banner()[0][:2], ("The update did not work", "The installer could not be saved or "
                             f"started ({error.__class__.__name__}). Click here to download it yourself."))
            self.assertFalse(self.app._updating.locked())

    def test_an_update_already_running_in_settings_is_not_a_failure(self):
        self.app.popups = mock.Mock(count=0)
        with mock.patch.object(app_mod.update, "install_release",
                               side_effect=app_mod.update.UpdateBusy("An update is already running")):
            self.app._install_update(self.newer())
        self.assertEqual(self.banner()[0][0], "Updating to version 9.0.0")  # still true: no "did not work"
        self.assertFalse(self.app._updating.locked())

    def test_no_new_offer_over_the_updating_banner(self):
        with self.app._updating:  # downloading
            self.check(asked=True)
        self.app.popups.show.assert_not_called()

    def test_toasts_say_where_to_go_since_their_click_opens_only_google(self):
        self.assertIsNone(self.app.popups)  # Windows toasts only
        self.app._update = self.newer()
        self.app._update_failed("GitHub returned 404", self.newer().page)
        body = self.app.toaster.show.call_args.args[1]
        self.assertEqual(body, f"GitHub returned 404. {app_mod.osutil.TRAY_HINT} and choose Update to version "
                               "9.0.0… to try again.")
        self.assertNotIn("Click here", body)

    def run_updates_start(self, previous=None, failed=None):
        self.app.stop.set()  # only the start: no checks
        with mock.patch.object(app_mod, "UPDATE_FIRST_CHECK", 0), \
             mock.patch.object(app_mod.update, "previous_version", return_value=previous), \
             mock.patch.object(app_mod.update, "installer_error", return_value=failed), \
             mock.patch.object(app_mod.update, "clean_downloads"):
            self.app._updates()

    def test_after_an_update_says_so_and_a_failed_installer_says_why(self):
        self.app.popups = mock.Mock(count=0)
        self.run_updates_start(previous="0.0.1")
        self.assertEqual(self.banner()[0][:2], (f"Updated to version {app_mod.__version__}", "Click here to see what's new"))
        self.run_updates_start(previous="0.0.1", failed="The running copy could not be closed")
        (title, body, *_), action = self.banner()
        self.assertEqual((title, body), ("The update did not work", "The running copy could not be closed. "
                                         "Click here to download it yourself."))
        self.click(action)[0].assert_called_once_with(app_mod.update.RELEASES_LATEST)
        self.app.popups = None
        self.run_updates_start(previous="0.0.1")
        self.assertEqual(self.app.toaster.show.call_args.args[1], "Your settings and sign-in stayed.")

    def test_own_notices_are_the_apps_not_chat(self):
        self.app.popups = mock.Mock(count=0)
        self.run_poll(FakeWatcher(error=ApiError(401, "UNAUTHENTICATED")))
        self.assertEqual(self.app.popups.show.call_args.args[4], "app")  # the bell and the app's name

    def parked_list(self):
        from gchat_notifier import parked
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(parked, "PARKED_FILE", Path(tmp.name) / "parked.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        return parked

    def wait_for(self, condition):
        for _ in range(100):  # the count is updated on a thread of its own
            if condition():
                return
            app_mod.time.sleep(0.02)
        self.fail("not reached")

    def test_parking_saves_and_counts_in_the_tray(self):
        from gchat_notifier.popup import Banner

        parked = self.parked_list()
        self.app._park_banner(Banner("Priya", "hi", "https://chat.google.com/", "spaces/A"))
        self.wait_for(lambda: self.app._parked_unread == 1)
        self.assertEqual([p.title for p in parked.load()], ["Priya"])
        parked.set_read(parked.load()[0].id, True)  # the Parked window, in its own process
        self.app._refresh_parked()
        self.assertEqual(self.app._parked_unread, 0)

    def test_read_elsewhere_marks_parked_read_but_a_meeting_ending_does_not(self):
        from gchat_notifier.popup import Banner

        parked = self.parked_list()
        for group in ("spaces/B", "mail:m1", "cal:e1"):
            parked.add(Banner("T", "b", "https://chat.google.com/", group))
        self.run_poll(FakeWatcher(PollResult(cleared=["spaces/B", "mail:m1", "cal:e1"])))
        self.assertEqual({p.group: p.read for p in parked.load()},
                         {"spaces/B": True, "mail:m1": True, "cal:e1": False})
        self.assertEqual(self.app._parked_unread, 1)

    def test_calendar_alerts_join_and_replace_by_clearing_first(self):
        reminder = Alert(source="calendar", group="cal:e1", title="Starting now: Standup", body="10:00",
                         url="https://meet.google.com/x", message="cal:e1#1")
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.return_value = PollResult(alerts=[reminder], cleared=["cal:e1"])
        order = []
        self.app.toaster.clear_group.side_effect = lambda g: order.append(("clear", g))
        self.app.toaster.show.side_effect = lambda *a, **k: order.append(("show", a[0]))
        self.run_poll(FakeWatcher())
        self.assertEqual(order, [("clear", "cal:e1"), ("show", "Starting now: Standup")])
        self.assertIn("+ Calendar", self.app.status)
        self.assertEqual(self.app.unread, 2)  # meetings are not unread messages

    def test_calendar_refusal_turns_off_calendar_and_restores_invite_emails(self):
        self.connect([app_mod.GMAIL_SCOPE, app_mod.CALENDAR_SCOPE])
        self.assertTrue(self.app.mail.skip_invites())
        self.app.calendar = mock.Mock()
        self.app.calendar.poll.side_effect = ApiError(403, "Request had insufficient authentication scopes")
        self.app.mail.poll = mock.Mock(return_value=PollResult())
        self.run_poll(FakeWatcher())
        self.assertIsNone(self.app.calendar)
        self.assertTrue(self.app.sources["calendar"].needs_signin)
        self.assertFalse(self.app.mail.skip_invites())  # invite emails alert as email again
        self.assertEqual(self.app.state, "ok")

    def test_sign_in_item_names_what_is_missing(self):
        self.app.sources["calendar"].needs_signin = True
        self.assertEqual(self.app._extra_access_label(), "Turn on calendar alerts (sign in)…")
        self.app.sources["mail"].needs_signin = True
        self.assertEqual(self.app._extra_access_label(), "Turn on calendar + email alerts (sign in)…")

    def connect(self, scopes, sub="1", email="me@example.com"):
        creds = mock.Mock(scopes=scopes)
        fake = mock.Mock()
        fake.whoami.return_value = {"sub": sub, "email": email}
        fake.display_name.return_value = "Me"
        with mock.patch.object(app_mod.auth, "load_credentials", return_value=creds), \
             mock.patch.object(app_mod, "AuthorizedSession"), \
             mock.patch.object(app_mod, "ChatClient", return_value=fake):
            self.assertTrue(self.app._connect())
        return fake

    def test_reconnect_keeps_source_watchers_for_the_same_account_only(self):
        self.connect([app_mod.GMAIL_SCOPE, app_mod.CALENDAR_SCOPE])
        mail, cal = self.app.mail, self.app.calendar
        self.app._need_sign_in("Google sign-in expired")
        self.connect([app_mod.GMAIL_SCOPE, app_mod.CALENDAR_SCOPE])
        self.assertIs(self.app.mail, mail)
        self.assertIs(self.app.calendar, cal)
        self.app._need_sign_in("Google sign-in expired")
        self.app._held = [(1.0, 0.0, alert(1))]  # held for the first account
        self.connect([app_mod.GMAIL_SCOPE, app_mod.CALENDAR_SCOPE], sub="2", email="other@example.com")
        self.assertIsNot(self.app.mail, mail)
        self.assertIsNot(self.app.calendar, cal)
        self.assertEqual(self.app._held, [])  # never shown under the other account

    def test_connect_wires_calendar_and_invite_filter(self):
        self.connect([app_mod.GMAIL_SCOPE, app_mod.CALENDAR_SCOPE])
        self.assertIsNotNone(self.app.calendar)
        self.assertTrue(self.app.mail.skip_invites())
        self.assertFalse(self.app.sources["calendar"].needs_signin)

    def test_connect_without_calendar_access_offers_sign_in(self):
        self.connect([app_mod.GMAIL_SCOPE])
        self.assertIsNone(self.app.calendar)
        self.assertTrue(self.app.sources["calendar"].needs_signin)
        self.assertFalse(self.app.mail.skip_invites())

    def settings_written(self, files=(2, 1, 1), **changes):
        """Simulate the Settings window writing config.json (and maybe the token)."""
        self.app._files = (1, 1, 1)
        new = dict(self.app.cfg, **changes)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(new), encoding="utf-8")
            with mock.patch.object(app_mod.App, "_settings_files", return_value=files), \
                    mock.patch.object(app_mod.config, "CONFIG_FILE", path), \
                    mock.patch.object(app_mod.config, "load", return_value=new):
                self.app._apply_settings_files()

    def test_unreadable_config_keeps_the_current_settings(self):
        self.app.cfg["alert_on"] = "all"
        self.app._files = (1, 1, 1)
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "config.json"
            broken.write_text('{"alert_on": "mentions",', encoding="utf-8")  # half written
            with mock.patch.object(app_mod.config, "CONFIG_FILE", broken), \
                    mock.patch.object(app_mod.App, "_settings_files", return_value=(2, 1, 1)), \
                    self.assertLogs("gchat_notifier.app", "WARNING"):
                self.app._apply_settings_files()
        self.assertEqual(self.app.cfg["alert_on"], "all")

    def test_alert_rules_and_banner_options_apply_at_once(self):
        watcher = self.app.watcher = FakeWatcher()
        self.app.popups = mock.Mock()
        cfg = self.app.cfg
        self.settings_written(alert_on="all", sound=False)
        self.assertIs(self.app.cfg, cfg)  # same dict: the watchers see the change
        self.assertEqual(self.app.cfg["alert_on"], "all")
        self.app.popups.configure.assert_called_once_with(False, 5)
        self.settings_written(alert_on="all", sound=False, nudge_minutes=0)  # nudges off, at once too
        self.assertEqual(self.app.popups.configure.call_args.args, (False, 0))
        self.assertIs(self.app.watcher, watcher)  # no reconnect needed

    def test_turning_a_source_off_reconnects_but_new_reminder_times_do_not(self):
        watcher = self.app.watcher = FakeWatcher()
        self.settings_written(calendar_reminder_minutes=[5])  # the calendar watcher reads it live
        self.assertIs(self.app.watcher, watcher)
        self.settings_written(email_alerts=False)
        self.assertIsNone(self.app.watcher)
        self.assertIs(self.app._parked_chat, watcher)  # Chat carries on where it was

    def test_banner_style_change_restarts(self):
        with mock.patch.object(self.app, "_restart") as restart:
            self.settings_written(popup_position="top-right" if self.app.cfg["popup_position"] == "windows"
                                  else "windows")
        restart.assert_called_once()
        self.assertEqual(self.app.cfg["popup_position"], "windows")  # unchanged until the restart

    def test_sign_in_and_out_from_settings(self):
        self.app.watcher = FakeWatcher()
        self.settings_written(files=(1, 1, 2))  # token written by Settings
        self.assertEqual(self.app.state, "starting")
        self.assertIsNone(self.app.watcher)
        self.settings_written(files=(1, 1, None))  # token removed by Settings
        self.assertEqual(self.app.state, "signin")

    def test_first_run_opens_settings_once(self):
        with mock.patch.object(app_mod.auth, "load_credentials", return_value=None), \
                mock.patch.object(app_mod, "CLIENT_SECRET_FILE", mock.Mock(exists=lambda: False)), \
                mock.patch.object(self.app, "_open_settings") as open_settings:
            self.assertFalse(self.app._connect())
            self.assertFalse(self.app._connect())
        open_settings.assert_called_once()
        self.assertIn("Settings", self.app.status)

    def test_worker_round_survives_unexpected_errors(self):
        self.app.watcher = FakeWatcher()
        with mock.patch.object(self.app, "_poll_once", side_effect=AttributeError("boom")), \
             self.assertLogs("gchat_notifier.app", "ERROR"):
            self.assertEqual(self.app._tick(15.0), app_mod.MAX_BACKOFF)
        self.assertEqual(self.app.state, "error")

    def test_offline_backs_off_but_comes_back_quickly(self):
        delay = 15.0
        for _ in range(6):
            delay = self.run_poll(FakeWatcher(error=ApiError(0, "ConnectionError")))
            self.app.watcher = None
        self.assertEqual(delay, 30.0)
        offline = FakeWatcher(error=ApiError(0, "x"))
        self.app.watcher = offline
        self.assertEqual(self.app._poll_once(offline, 50.0), app_mod.OFFLINE_MAX_BACKOFF)
        self.assertEqual(self.app.state, "error")
        self.assertEqual(self.app.status, "Offline, retrying")

    def test_reconnect_to_same_account_keeps_watchers(self):
        old = app_mod.Watcher(mock.Mock(), self.app.cfg, "users/1")
        self.app.watcher = old
        self.app._need_sign_in("Google sign-in expired")
        self.assertIsNone(self.app.watcher)
        creds = mock.Mock(scopes=[app_mod.GMAIL_SCOPE])
        fake = mock.Mock()
        fake.whoami.return_value = {"sub": "1", "email": "me@example.com"}
        with mock.patch.object(app_mod.auth, "load_credentials", return_value=creds), \
             mock.patch.object(app_mod, "AuthorizedSession"), \
             mock.patch.object(app_mod, "ChatClient", return_value=fake):
            self.assertTrue(self.app._connect())
        self.assertIs(self.app.watcher, old)
        self.assertIs(old.c, fake)
        self.assertEqual(self.app._next_signin_notice, 0.0)  # a later expiry alerts again

    def test_rate_limit_backs_off_and_honours_retry_after(self):
        delay = self.run_poll(FakeWatcher(error=ApiError(429, "RESOURCE_EXHAUSTED", retry_after=90)))
        self.assertEqual(delay, 90)
        self.assertEqual(self.app.state, "error")
        down = FakeWatcher(error=ApiError(503, "UNAVAILABLE"))
        self.app.watcher = down
        delay = self.app._poll_once(down, 200.0)
        self.assertEqual(delay, app_mod.MAX_BACKOFF)


if __name__ == "__main__":
    unittest.main()
