import unittest
from datetime import datetime, timedelta, timezone

from gchat_notifier import launcher
from gchat_notifier.calendar_watch import CalendarWatcher, event_page, is_meeting, join_url
from gchat_notifier.chat_client import ApiError
from gchat_notifier.config import DEFAULTS

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def event(eid, start, minutes=30, **extra):
    ev = {"id": eid, "status": "confirmed", "summary": f"Meeting {eid}",
          "start": {"dateTime": iso(start)}, "end": {"dateTime": iso(start + timedelta(minutes=minutes))},
          "htmlLink": f"https://www.google.com/calendar/event?eid={eid}"}
    ev.update(extra)
    return ev


def invite(eid, start, response="needsAction", **extra):
    return event(eid, start, organizer={"email": "boss@example.com", "displayName": "Boss"},
                 attendees=[{"self": True, "responseStatus": response}], **extra)


class FakeCalendar:
    def __init__(self):
        self.events = []  # what upcoming() returns
        self.changes = []  # what changed_since() returns next
        self.upcoming_calls = 0
        self.error = None

    def upcoming(self, start, end, max_pages=3):
        self.upcoming_calls += 1
        if self.error:
            raise self.error
        lo, hi = datetime.fromisoformat(start), datetime.fromisoformat(end)
        return [e for e in self.events
                if lo <= datetime.fromisoformat((e["end"].get("dateTime") or "9999-01-01T00:00:00+00:00")) and
                datetime.fromisoformat(e["start"].get("dateTime") or "0001-01-01T00:00:00+00:00") <= hi]

    def pending_invites(self, start, end):
        return list(self.events)

    more = False

    def changed_since(self, updated_min):
        out, self.changes = self.changes, []
        return out, self.more


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t.timestamp()

    def advance(self, **kw):
        self.t += timedelta(**kw)


def make(**cfg):
    conf = dict(DEFAULTS)
    conf["calendar_refresh_seconds"] = 15
    conf.update(cfg)
    clock = Clock(T0)
    cal = FakeCalendar()
    return cal, clock, CalendarWatcher(cal, conf, clock=clock)


class ReminderTests(unittest.TestCase):
    def test_ten_then_one_minute_reminders_replace_each_other(self):
        cal, clock, w = make()
        cal.events = [event("a", T0 + timedelta(minutes=12), hangoutLink="https://meet.google.com/abc-defg-hij")]
        self.assertEqual(w.poll().alerts, [])  # 12 min away
        clock.advance(minutes=2)
        r10 = w.poll()
        self.assertEqual([a.title for a in r10.alerts], ["In 10 min: Meeting a"])
        self.assertGreater(r10.alerts[0].starts_at, 0)  # so a late banner can say how far off it is
        self.assertEqual(r10.alerts[0].url, "https://meet.google.com/abc-defg-hij")
        self.assertEqual(r10.alerts[0].source, "calendar")
        clock.advance(seconds=30)
        self.assertEqual(w.poll().alerts, [])  # shown once
        clock.advance(minutes=8, seconds=30)
        r1 = w.poll()
        self.assertEqual([a.title for a in r1.alerts], ["Starting now: Meeting a"])
        self.assertEqual(r1.cleared, ["cal:a"])  # the 10-minute banner goes away first

    def test_meeting_name_hidden_when_calendar_text_is_off(self):
        cal, clock, w = make(show_text={**DEFAULTS["show_text"], "calendar": False})
        cal.events = [event("a", T0 + timedelta(minutes=10))]
        self.assertEqual([a.title for a in w.poll().alerts], ["In 10 min: Meeting"])

    def test_late_start_shows_only_the_latest_due_reminder(self):
        cal, clock, w = make()
        cal.events = [event("a", T0 + timedelta(seconds=40))]
        self.assertEqual([a.title for a in w.poll().alerts], ["Starting now: Meeting a"])
        clock.advance(seconds=15)
        self.assertEqual(w.poll().alerts, [])  # the 10-minute one never follows

    def test_banner_closes_when_meeting_ends_or_is_cancelled(self):
        cal, clock, w = make()
        cal.events = [event("a", T0 + timedelta(minutes=5), minutes=15), event("b", T0 + timedelta(minutes=8))]
        self.assertEqual(len(w.poll().alerts), 2)
        cal.events = [cal.events[0]]  # b cancelled / moved away
        clock.advance(seconds=15)
        self.assertIn("cal:b", w.poll().cleared)
        clock.advance(minutes=21)  # a is over
        self.assertIn("cal:a", w.poll().cleared)

    def test_declined_meetings_still_remind_and_say_so(self):
        cal, clock, w = make()
        cal.events = [invite("d", T0 + timedelta(minutes=10), response="declined")]
        alerts = w.poll().alerts
        self.assertEqual(len(alerts), 1)
        self.assertIn("you declined", alerts[0].body)

    def test_all_day_and_non_meetings_are_skipped(self):
        all_day = {"id": "x", "status": "confirmed", "start": {"date": "2026-11-30"}, "end": {"date": "2026-12-01"}}
        self.assertFalse(is_meeting(all_day))
        self.assertFalse(is_meeting(event("o", T0, eventType="outOfOffice")))
        self.assertFalse(is_meeting(event("c", T0, status="cancelled")))
        self.assertTrue(is_meeting(event("m", T0)))

    def test_long_gap_between_polls_still_reminds(self):
        # Polling backed off for 20 min: the cache is refreshed by time, so the meeting
        # that entered the window meanwhile still gets its reminder.
        cal, clock, w = make()
        cal.events = [event("a", T0 + timedelta(minutes=25))]
        self.assertEqual(w.poll().alerts, [])
        clock.advance(minutes=20)
        self.assertEqual([a.title for a in w.poll().alerts], ["In 5 min: Meeting a"])

    def test_google_asked_at_most_once_per_refresh_interval(self):
        cal, clock, w = make(calendar_refresh_seconds=60)
        cal.events = [event("a", T0 + timedelta(minutes=5))]
        w.poll()
        calls = cal.upcoming_calls
        for _ in range(3):
            clock.advance(seconds=15)
            w.poll()
        self.assertEqual(cal.upcoming_calls, calls)  # reminders came from the cache
        clock.advance(seconds=15)
        w.poll()
        self.assertEqual(cal.upcoming_calls, calls + 1)

    def test_custom_minutes(self):
        cal, clock, w = make(calendar_reminder_minutes=[5])
        cal.events = [event("a", T0 + timedelta(minutes=9))]
        self.assertEqual(w.poll().alerts, [])
        clock.advance(minutes=4)
        self.assertEqual([a.title for a in w.poll().alerts], ["In 5 min: Meeting a"])

    def test_event_links_are_rebuilt_on_a_host_the_launcher_opens(self):
        url = event_page(event("abc", T0))  # API gives https://www.google.com/calendar/event?eid=abc
        self.assertEqual(url, "https://calendar.google.com/calendar/event?eid=abc")
        self.assertEqual(launcher.parse_launch_uri(launcher.build_launch_uri(url)), url)
        self.assertEqual(event_page({"id": "x"}), "https://calendar.google.com/")
        self.assertEqual(event_page({"htmlLink": "https://www.google.com/calendar/event?eid=a%26b"}),
                         "https://calendar.google.com/calendar/event?eid=a%26b")

    def test_join_url_is_meet_or_the_event_page_never_a_third_party_link(self):
        self.assertEqual(join_url(event("a", T0, hangoutLink="https://meet.google.com/x")), "https://meet.google.com/x")
        zoom = {"entryPoints": [{"entryPointType": "video", "uri": "https://zoom.us/j/1"}]}
        self.assertEqual(join_url(event("b", T0, conferenceData=zoom)),
                         "https://calendar.google.com/calendar/event?eid=b")  # event page shows the Zoom link
        self.assertEqual(join_url(event("c", T0)), "https://calendar.google.com/calendar/event?eid=c")

    def test_failing_fetch_backs_off_itself_and_reminders_keep_coming(self):
        cal, clock, w = make()
        cal.events = [event("a", T0 + timedelta(minutes=11))]
        w.poll()
        cal.error = ApiError(503, "UNAVAILABLE")  # Calendar down from here on
        clock.advance(minutes=1, seconds=5)
        result = w.poll()
        self.assertIsNone(result.error)  # nothing for the app to back off: the watcher handles it
        self.assertEqual([a.title for a in result.alerts], ["In 10 min: Meeting a"])
        clock.advance(minutes=9)  # every poll still checks the cache
        self.assertEqual([a.title for a in w.poll().alerts], ["Starting now: Meeting a"])
        self.assertGreater(w._fetch_delay, 0)

    def test_refusal_is_raised_but_throttling_403_is_not(self):
        cal, clock, w = make()
        cal.error = ApiError(403, "Rate Limit Exceeded", reason="rateLimitExceeded")
        self.assertIsNone(w.poll().error)  # backs off quietly
        clock.advance(minutes=10)
        cal.error = ApiError(403, "insufficient scopes", reason="insufficientPermissions")
        with self.assertRaises(ApiError):
            w.poll()

    def test_rescheduled_meeting_closes_its_old_banner(self):
        cal, clock, w = make()
        cal.events = [event("a", T0 + timedelta(minutes=9))]
        self.assertEqual(len(w.poll().alerts), 1)
        cal.events = [event("a", T0 + timedelta(minutes=12))]  # moved 3 min later
        clock.advance(seconds=15)
        self.assertIn("cal:a", w.poll().cleared)
        self.assertNotIn("a", w.showing)

    def test_next_due_points_at_the_next_reminder(self):
        cal, clock, w = make(calendar_refresh_seconds=3600)  # next fetch far away
        cal.events = [event("a", T0 + timedelta(minutes=12))]
        w.poll()
        self.assertAlmostEqual(w.next_due(), 120, delta=1)  # 10-min reminder in 2 min
        clock.advance(minutes=2)
        w.poll()
        self.assertAlmostEqual(w.next_due(), 540, delta=1)  # then the 1-min one


class InviteTests(unittest.TestCase):
    def test_new_invite_alerts_once_and_clears_when_answered(self):
        cal, clock, w = make()
        w.poll()  # start: existing invites are not new
        cal.changes = [invite("i1", T0 + timedelta(days=1))]
        clock.advance(seconds=15)
        alerts = w.poll().alerts
        self.assertEqual([a.title for a in alerts], ["New invite: Meeting i1"])
        self.assertIn("from Boss", alerts[0].body)
        self.assertEqual(alerts[0].group, "cal:invite:i1")
        cal.changes = [invite("i1", T0 + timedelta(days=1, hours=1))]  # time changed, still open
        clock.advance(seconds=15)
        self.assertEqual(w.poll().alerts, [])
        cal.changes = [invite("i1", T0 + timedelta(days=1), response="accepted")]
        clock.advance(seconds=15)
        self.assertEqual(w.poll().cleared, ["cal:invite:i1"])

    def test_invites_pending_at_start_do_not_alert_when_edited(self):
        cal, clock, w = make()
        pending = invite("old", T0 + timedelta(days=3))
        weekly = invite("wk_20261205T050000Z", T0 + timedelta(days=5))  # an instance of a series
        cal.events = [pending, weekly]
        w.poll()  # start: remembers both
        cal.changes = [invite("old", T0 + timedelta(days=3, hours=1)),
                       invite("wk", T0 - timedelta(days=30), recurrence=["RRULE:FREQ=WEEKLY"])]
        clock.advance(seconds=15)
        self.assertEqual(w.poll().alerts, [])
        cal.changes = [invite("new", T0 + timedelta(days=2))]
        clock.advance(seconds=15)
        self.assertEqual([a.group for a in w.poll().alerts], ["cal:invite:new"])

    def test_too_old_checkpoint_starts_over_instead_of_failing(self):
        cal, clock, w = make()
        w.poll()

        def refuse(updated_min):
            raise ApiError(410, "updatedMin too old")
        cal.changed_since = refuse
        clock.advance(seconds=15)
        self.assertIsNone(w.poll().error)  # no error surfaces; the source keeps running
        self.assertIsNone(w._checked)  # re-seeds on the next refresh
        cal.changed_since = lambda updated_min: ([], False)
        clock.advance(seconds=15)
        w.poll()
        self.assertIsNotNone(w._checked)

    def test_catch_up_resumes_after_the_last_change_read(self):
        cal, clock, w = make()
        w.poll()
        cal.more = True  # Google said more pages remain (page sizes alone do not tell)
        cal.changes = [dict(invite("a", T0 + timedelta(days=1)), updated="2026-11-30T10:00:01Z"),
                       dict(invite("b", T0 + timedelta(days=1)), updated="2026-11-30T10:00:02Z")]
        clock.advance(minutes=5)
        self.assertEqual(len(w.poll().alerts), 2)
        self.assertEqual(w._checked, "2026-11-30T10:00:02Z")  # not "now": more are waiting

    def test_recurring_invite_says_recurring_and_stays_until_answered(self):
        cal, clock, w = make()
        w.poll()
        cal.changes = [invite("rs", T0 - timedelta(days=60), recurrence=["RRULE:FREQ=WEEKLY"]),
                       invite("rs2_20261201T050000Z", T0 + timedelta(hours=1))]  # changed occurrence
        clock.advance(seconds=15)
        alerts = w.poll().alerts
        self.assertTrue(alerts[0].body.startswith("Recurring meeting"))
        self.assertEqual(w.open_invites, {"rs": None, "rs2": None})
        clock.advance(days=1)
        self.assertEqual(w.poll().cleared, [])  # an occurrence ending does not close the series

    def test_invite_banner_closes_once_the_meeting_is_over(self):
        cal, clock, w = make()
        w.poll()
        cal.changes = [invite("soon", T0 + timedelta(minutes=30))]
        clock.advance(seconds=15)
        self.assertEqual(len(w.poll().alerts), 1)
        clock.advance(hours=1)  # never answered, meeting over
        self.assertIn("cal:invite:soon", w.poll().cleared)
        self.assertEqual(w.open_invites, {})

    def test_own_events_and_answered_ones_are_not_invites(self):
        cal, clock, w = make()
        w.poll()
        mine = event("m", T0 + timedelta(days=1), organizer={"self": True},
                     attendees=[{"self": True, "responseStatus": "needsAction"}])
        cal.changes = [mine, invite("a", T0 + timedelta(days=1), response="accepted")]
        clock.advance(seconds=15)
        self.assertEqual(w.poll().alerts, [])

    def test_added_to_old_recurring_series_still_alerts(self):
        cal, clock, w = make()
        w.poll()
        series = invite("r", T0 - timedelta(days=90), recurrence=["RRULE:FREQ=WEEKLY"])
        past_one_off = invite("p", T0 - timedelta(days=2))
        cal.changes = [series, past_one_off]
        clock.advance(seconds=15)
        self.assertEqual([a.group for a in w.poll().alerts], ["cal:invite:r"])

    def test_all_day_invite_does_not_crash(self):
        cal, clock, w = make()
        w.poll()
        cal.changes = [{"id": "ad", "status": "confirmed", "summary": "Offsite",
                        "start": {"date": "2026-12-05"}, "end": {"date": "2026-12-06"},
                        "organizer": {"email": "hr@example.com"},
                        "attendees": [{"self": True, "responseStatus": "needsAction"}]}]
        clock.advance(seconds=15)
        alerts = w.poll().alerts
        self.assertEqual(alerts[0].body, "All day · from hr@example.com")

    def test_invites_switch_off(self):
        cal, clock, w = make(calendar_invites=False)
        w.poll()
        cal.changes = [invite("i1", T0 + timedelta(days=1))]
        clock.advance(seconds=15)
        self.assertEqual(w.poll().alerts, [])


if __name__ == "__main__":
    unittest.main()
