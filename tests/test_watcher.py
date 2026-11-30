import unittest
from unittest import mock

from gchat_notifier.chat_client import ApiError
from gchat_notifier.config import DEFAULTS
from gchat_notifier.watcher import Watcher, is_after, parse_ts, space_url

ME = "users/1"
ALICE = "users/2"


class FakeClient:
    def __init__(self):
        self.spaces = {}
        self.messages = {}  # space -> list of messages
        self.read = {}  # space -> lastReadTime
        self.settings = {}  # space -> dict
        self.settings_error = None
        self.names = {ALICE: "Alice Rao"}
        self.list_messages_error = None
        self.calls = []

    def add_space(self, name, kind="SPACE", display="Team", last=None):
        self.spaces[name] = {"name": name, "spaceType": kind, "displayName": display,
                             "lastActiveTime": last}

    def post(self, space, mid, created, sender=ALICE, text="hi", **extra):
        msg = {"name": f"{space}/messages/{mid}", "createTime": created,
               "sender": {"name": sender, "type": "HUMAN"}, "text": text, **extra}
        self.messages.setdefault(space, []).append(msg)
        self.spaces[space]["lastActiveTime"] = created
        return msg

    # client API
    def list_spaces(self):
        self.calls.append("spaces")
        return [dict(s) for s in self.spaces.values()]

    def list_messages_after(self, space, after, max_pages=3):
        self.calls.append(("messages", space, after))
        if self.list_messages_error:
            raise self.list_messages_error
        return [m for m in self.messages.get(space, []) if is_after(m["createTime"], after)]

    def last_read_time(self, space):
        return self.read.get(space)

    def notification_setting(self, space):
        if self.settings_error:
            raise self.settings_error
        return self.settings.get(space, {"notificationSetting": "ALL", "muteSetting": "UNMUTED"})

    def display_name(self, user):
        return self.names.get(user)


def make(clock_value=1_000_000.0, alert_on="all", my_name=None):
    client = FakeClient()
    cfg = dict(DEFAULTS)
    cfg["readstate_every_polls"] = 1
    cfg["alert_on"] = alert_on
    watcher = Watcher(client, cfg, ME, clock=lambda: clock_value, my_name=my_name)
    return client, watcher


MENTION_ME = [{"type": "USER_MENTION", "userMention": {"user": {"name": ME}}}]
MENTION_ALL = [{"type": "USER_MENTION", "userMention": {"user": {"name": "users/all"}}}]
MENTION_OTHER = [{"type": "USER_MENTION", "userMention": {"user": {"name": ALICE}}}]


class CheckReadTests(unittest.TestCase):
    def setUp(self):
        self.client, self.w = make()
        self.w.unread = {"spaces/A": T1, "spaces/B": T1}

    def test_only_spaces_read_up_to_their_newest_alert_clear(self):
        self.client.read = {"spaces/A": T1, "spaces/B": T0}
        self.assertEqual(self.w.check_read(["spaces/A", "spaces/B", "spaces/X"]), (["spaces/A"], True))
        self.assertEqual(list(self.w.unread), ["spaces/B"])  # count lowered at once

    def test_unreachable_stops_and_says_so(self):
        with mock.patch.object(self.client, "last_read_time", side_effect=ApiError(503, "UNAVAILABLE")):
            self.assertEqual(self.w.check_read(["spaces/A"]), ([], False))
        self.assertIn("spaces/A", self.w.unread)


class MentionsOnlyTests(unittest.TestCase):
    def setUp(self):
        self.client, self.w = make(alert_on="mentions", my_name="Alex Doe")
        self.client.add_space("spaces/S", display="Team Dev", last=T0)
        self.client.add_space("spaces/D", kind="DIRECT_MESSAGE", display="", last=T0)
        self.w.poll()

    def titles(self):
        return [a.title for a in self.w.poll().alerts]

    def test_plain_space_message_is_silent(self):
        self.client.post("spaces/S", "m1", T1, text="deploy done")
        self.client.post("spaces/S", "m2", T2, text="@Alice see this", annotations=MENTION_OTHER)
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.w.unread_count, 0)

    def test_mention_of_me_alerts(self):
        self.client.post("spaces/S", "m1", T1, text="@Alex Doe pls check", annotations=MENTION_ME)
        self.assertEqual(self.titles(), ["@ Alice Rao in Team Dev"])
        self.assertEqual(self.w.unread_count, 1)

    def test_name_typed_without_mention_tag_still_counts(self):
        self.client.post("spaces/S", "m1", T1, text="fyi @alex doe the build is green")
        self.assertEqual(len(self.titles()), 1)

    def test_at_all_and_dm_follow_switches(self):
        self.client.post("spaces/S", "m1", T1, annotations=MENTION_ALL)
        self.client.post("spaces/D", "m2", T1, text="hey")
        self.assertEqual(len(self.titles()), 2)
        self.w.cfg["mentions_include_all"] = False
        self.w.cfg["mentions_include_direct_messages"] = False
        self.client.post("spaces/S", "m3", T2, annotations=MENTION_ALL)
        self.client.post("spaces/D", "m4", T2, text="again")
        self.assertEqual(self.titles(), [])

    def test_replying_in_chat_closes_that_spaces_alerts(self):
        self.client.post("spaces/S", "m1", T1, annotations=MENTION_ME)
        self.assertEqual(len(self.titles()), 1)
        self.client.post("spaces/S", "m2", T2, sender=ME, text="on it")
        result = self.w.poll()
        self.assertIn("spaces/S", result.cleared)
        self.assertEqual(self.w.unread_count, 0)
        self.assertEqual(self.w.poll().cleared, [])  # reported once

    def test_muted_space_stays_silent_even_for_mentions(self):
        self.client.settings["spaces/S"] = {"muteSetting": "MUTED"}
        self.client.post("spaces/S", "m1", T1, annotations=MENTION_ME)
        self.assertEqual(self.titles(), [])

    def test_seed_counts_only_spaces_with_unread_mentions(self):
        client, w = make(clock_value=parse_ts("2026-11-20T12:00:00Z").timestamp(), alert_on="mentions")
        client.add_space("spaces/Busy", last=T0)
        client.add_space("spaces/Ping", last=T0)
        client.add_space("spaces/DM", kind="DIRECT_MESSAGE", display="", last=T0)
        client.post("spaces/Busy", "b1", T1)
        client.post("spaces/Ping", "p1", T1, annotations=MENTION_ME)
        client.post("spaces/DM", "d1", T1)
        for name in ("spaces/Busy", "spaces/Ping", "spaces/DM"):
            client.read[name] = T0
        w.poll()
        self.assertEqual(set(w.unread), {"spaces/Ping", "spaces/DM"})


T0 = "2026-11-20T10:00:00Z"
T1 = "2026-11-20T10:00:05.123456789Z"
T2 = "2026-11-20T10:00:09Z"


class TimestampTests(unittest.TestCase):
    def test_nanoseconds_parse_and_order(self):
        self.assertIsNotNone(parse_ts(T1))
        self.assertTrue(is_after(T1, T0))
        self.assertTrue(is_after("2026-11-20T10:00:05.5Z", "2026-11-20T10:00:05Z"))  # lexical order would say no
        self.assertFalse(is_after(None, T0))
        self.assertTrue(is_after(T0, None))


class WatcherTests(unittest.TestCase):
    def test_first_poll_is_silent(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        client.post("spaces/A", "m0", T0)
        self.assertEqual(w.poll().alerts, [])

    def test_dm_from_someone_alerts_with_resolved_name(self):
        client, w = make()
        client.add_space("spaces/D", kind="DIRECT_MESSAGE", display="", last=T0)
        w.poll()
        client.post("spaces/D", "m1", T1, text="  can you\n check   prod? ")
        alerts = w.poll().alerts
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].title, "Alice Rao")
        self.assertEqual(alerts[0].body, "can you check prod?")
        self.assertEqual(alerts[0].url, "https://chat.google.com/dm/D")
        self.assertEqual(w.unread_count, 1)

    def test_space_title_and_own_message_ignored(self):
        client, w = make()
        client.add_space("spaces/A", display="Team Dev", last=T0)
        w.poll()
        client.post("spaces/A", "m1", T1, sender=ME)
        self.assertEqual(w.poll().alerts, [])
        client.post("spaces/A", "m2", T2)
        alerts = w.poll().alerts
        self.assertEqual([a.title for a in alerts], ["Alice Rao in Team Dev"])

    def test_quiet_space_costs_no_message_call(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        client.calls.clear()
        w.poll()
        self.assertEqual(client.calls, ["spaces"])

    def test_same_message_never_alerts_twice(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        client.post("spaces/A", "m1", T1)
        self.assertEqual(len(w.poll().alerts), 1)
        w.watermark["spaces/A"] = T0  # simulate a watermark that lagged behind
        client.spaces["spaces/A"]["lastActiveTime"] = T2
        self.assertEqual(w.poll().alerts, [])

    def test_muted_and_off_spaces_are_silent(self):
        client, w = make()
        client.add_space("spaces/M", last=T0)
        client.add_space("spaces/O", last=T0)
        client.settings["spaces/M"] = {"notificationSetting": "ALL", "muteSetting": "MUTED"}
        client.settings["spaces/O"] = {"notificationSetting": "OFF"}
        w.poll()
        client.post("spaces/M", "m1", T1)
        client.post("spaces/O", "m2", T1)
        self.assertEqual(w.poll().alerts, [])
        self.assertEqual(w.unread_count, 0)

    def test_for_you_only_alerts_on_mention(self):
        client, w = make()
        client.add_space("spaces/F", last=T0)
        client.settings["spaces/F"] = {"notificationSetting": "FOR_YOU"}
        w.poll()
        client.post("spaces/F", "m1", T1)
        self.assertEqual(w.poll().alerts, [])
        client.post("spaces/F", "m2", T2, annotations=MENTION_ME)
        alerts = w.poll().alerts
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].title.startswith("@ "))

    def test_main_conversations_skips_thread_replies(self):
        client, w = make()
        client.add_space("spaces/C", last=T0)
        client.settings["spaces/C"] = {"notificationSetting": "MAIN_CONVERSATIONS"}
        w.poll()
        client.post("spaces/C", "m1", T1, threadReply=True)
        self.assertEqual(w.poll().alerts, [])
        client.post("spaces/C", "m2", T2)
        self.assertEqual(len(w.poll().alerts), 1)

    def test_settings_api_refused_falls_back_to_alert_all(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        client.settings_error = ApiError(403, "PERMISSION_DENIED")
        w.poll()
        client.post("spaces/A", "m1", T1)
        self.assertEqual(len(w.poll().alerts), 1)
        self.assertFalse(w._settings_api)

    def test_read_in_chat_clears_unread(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        client.post("spaces/A", "m1", T1)
        w.poll()
        self.assertEqual(w.unread_count, 1)
        client.read["spaces/A"] = T2
        result = w.poll()
        self.assertEqual(result.cleared, ["spaces/A"])
        self.assertEqual(w.unread_count, 0)

    def test_seed_counts_unread_recent_spaces(self):
        client, w = make(clock_value=parse_ts("2026-11-20T12:00:00Z").timestamp())
        client.add_space("spaces/A", last=T0)
        client.add_space("spaces/B", last=T0)
        client.add_space("spaces/Old", last="2026-10-01T00:00:00Z")
        client.read["spaces/B"] = T2
        w.poll()
        self.assertEqual(set(w.unread), {"spaces/A"})

    def test_transient_error_keeps_alerts_found_and_retries_rest(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        client.post("spaces/A", "m1", T1)
        client.list_messages_error = ApiError(429, "RESOURCE_EXHAUSTED", retry_after=30)
        result = w.poll()
        self.assertIsNotNone(result.error)
        self.assertEqual(w.watermark["spaces/A"], T0)  # not advanced, retried next poll
        client.list_messages_error = None
        self.assertEqual(len(w.poll().alerts), 1)

    def test_network_drop_mid_poll_keeps_alerts_already_found(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        client.add_space("spaces/B", last=T0)
        w.poll()
        client.post("spaces/A", "a1", T1)
        client.post("spaces/B", "b1", T1)
        real = client.list_messages_after

        def flaky(space, after, max_pages=3):
            if space == "spaces/B":
                raise ApiError(0, "ConnectionError")
            return real(space, after, max_pages)
        client.list_messages_after = flaky
        result = w.poll()
        self.assertEqual([a.message for a in result.alerts], ["spaces/A/messages/a1"])
        self.assertTrue(result.error.transient)
        client.list_messages_after = real
        self.assertEqual([a.message for a in w.poll().alerts], ["spaces/B/messages/b1"])

    def test_more_than_one_fetch_resumes_instead_of_skipping_newest(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        w.FETCH_LIMIT = 2  # pretend the API returned a full set of pages
        real = client.list_messages_after
        client.list_messages_after = lambda s, a, max_pages=3: real(s, a)[:2]
        for i, sec in enumerate((1, 2, 3)):
            client.post("spaces/A", f"m{i}", f"2026-11-20T10:00:0{sec}Z")
        self.assertEqual(len(w.poll().alerts), 2)
        self.assertEqual([a.message for a in w.poll().alerts], ["spaces/A/messages/m2"])  # not skipped

    def test_space_joined_later_starts_from_previous_listing(self):
        client, w = make()
        w.poll()  # app start
        old = "2026-01-01T00:00:00Z"
        client.add_space("spaces/N", last=old)
        client.post("spaces/N", "old", old)  # history from before you joined
        w.poll()
        self.assertEqual(w.poll().alerts, [])
        self.assertIsNotNone(w.listed_at)

    def test_sender_name_refreshed_after_a_day(self):
        now = [1_000_000.0]
        client, w = make()
        w.clock = lambda: now[0]
        sender = {"name": ALICE}
        self.assertEqual(w._sender_name(sender), "Alice Rao")
        client.names[ALICE] = "Alice R. Kumar"
        self.assertEqual(w._sender_name(sender), "Alice Rao")  # cached
        now[0] += w.NAME_TTL + 1
        self.assertEqual(w._sender_name(sender), "Alice R. Kumar")

    def test_forbidden_space_is_skipped_not_retried(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        client.post("spaces/A", "m1", T1)
        client.list_messages_error = ApiError(403, "PERMISSION_DENIED")
        self.assertEqual(w.poll().alerts, [])
        self.assertEqual(w.watermark["spaces/A"], T1)

    def test_preview_off_and_attachment_text(self):
        client, w = make()
        client.add_space("spaces/A", last=T0)
        w.poll()
        client.post("spaces/A", "m1", T1, text="", attachment=[{"name": "x"}])
        self.assertEqual(w.poll().alerts[0].body, "Sent an attachment")
        w.cfg["show_text"] = {**w.cfg["show_text"], "chat": False}  # a new dict: DEFAULTS stays as it is
        client.post("spaces/A", "m2", T2, text="secret")
        self.assertEqual(w.poll().alerts[0].body, "New message")

    def test_direct_messages_and_spaces_are_separate_kinds(self):
        client, w = make(alert_on="all")
        client.add_space("spaces/A", last=T0)
        client.add_space("spaces/D", kind="DIRECT_MESSAGE", display="", last=T0)
        w.poll()
        w.cfg["show_text"] = {**w.cfg["show_text"], "chat_dm": False}
        client.post("spaces/A", "m1", T1, text="space text")
        client.post("spaces/D", "m2", T1, text="dm text")
        by_group = {a.group: a for a in w.poll().alerts}
        self.assertEqual((by_group["spaces/A"].kind, by_group["spaces/A"].body), ("chat", "space text"))
        self.assertEqual((by_group["spaces/D"].kind, by_group["spaces/D"].body), ("chat_dm", "New message"))


class SpaceUrlTests(unittest.TestCase):
    def test_space_uri_preferred_when_chat_host(self):
        self.assertEqual(space_url({"name": "spaces/A", "spaceUri": "https://chat.google.com/room/A?cls=7"}),
                         "https://chat.google.com/room/A?cls=7")

    def test_built_url_for_other_hosts(self):
        self.assertEqual(space_url({"name": "spaces/G", "spaceType": "GROUP_CHAT",
                                    "spaceUri": "https://mail.google.com/chat/#chat/space/G"}),
                         "https://chat.google.com/room/G")
        self.assertEqual(space_url({"name": "spaces/D", "spaceType": "DIRECT_MESSAGE"}),
                         "https://chat.google.com/dm/D")


if __name__ == "__main__":
    unittest.main()
