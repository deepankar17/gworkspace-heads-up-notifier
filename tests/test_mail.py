import unittest

from gchat_notifier.chat_client import ApiError
from gchat_notifier.config import DEFAULTS
from gchat_notifier.mail import MailWatcher, gmail_url, is_new_invitation

ME = "alex@example.com"


class FakeMail:
    def __init__(self):
        self.inbox = []  # newest first: message ids that are unread in the Inbox
        self.meta = {}
        self.error = None
        self.calls = 0
        self.label_calls = 0
        self.queries = []
        self.ics = set()  # ids that carry an .ics file
        self.ics_error = None

    def add(self, mid, to=ME, cc="", frm="Priya Shah <priya@example.com>", subject="Release", snippet="Please check",
            ics=False):
        self.meta[mid] = {"id": mid, "threadId": "t" + mid, "labelIds": ["INBOX", "UNREAD"], "snippet": snippet,
                          "payload": {"headers": [
                              {"name": "From", "value": frm}, {"name": "To", "value": to},
                              {"name": "Cc", "value": cc}, {"name": "Subject", "value": subject}]}}
        self.inbox.insert(0, mid)
        if ics:
            self.ics.add(mid)

    def read(self, mid):
        self.inbox.remove(mid)
        self.meta[mid]["labelIds"] = ["INBOX"]

    def unread_inbox_ids(self, query, limit=50):
        self.queries.append(query)
        if "filename:ics" in query:
            if self.ics_error:
                raise self.ics_error
            return [m for m in self.inbox if m in self.ics][:limit]
        return self.inbox[:limit]

    def metadata(self, mid):
        self.calls += 1
        if self.error:
            raise self.error
        return self.meta[mid]

    aliases = set()

    def send_as_addresses(self):
        return {ME} | self.aliases

    def labels(self, mid):
        self.label_calls += 1
        return set(self.meta[mid]["labelIds"])


def make(**cfg):
    client = FakeMail()
    conf = dict(DEFAULTS)
    conf["readstate_every_polls"] = 1
    conf.update(cfg)
    return client, MailWatcher(client, conf, "Alex@Example.com")


class MailWatcherTests(unittest.TestCase):
    def test_first_poll_silent_but_counts_waiting_mail_to_me(self):
        client, w = make()
        client.add("a")
        client.add("b", to="dev-team@example.com")
        self.assertEqual(w.poll().alerts, [])
        self.assertEqual(w.unread_count, 1)

    def test_gmail_narrows_the_list_server_side(self):
        client, w = make()
        w.poll()
        self.assertEqual(client.queries[-1], "to:me -from:me")
        client, w = make(email_include_cc=True)
        w.poll()
        self.assertEqual(client.queries[-1], "{to:me cc:me} -from:me")

    def test_new_mail_to_me_alerts(self):
        client, w = make()
        w.poll()
        client.add("m1", to=f"Someone <x@example.com>, Alex Doe <{ME}>",
                   subject="  Prod   release ", snippet="Hi Alex, it&#39;s ready &amp; tested")
        alerts = w.poll().alerts
        self.assertEqual(len(alerts), 1)
        a = alerts[0]
        self.assertEqual((a.source, a.group, a.title), ("mail", "mail:m1", "Priya Shah"))
        self.assertEqual(a.body, "Prod release — Hi Alex, it's ready & tested")
        self.assertEqual(a.url, "https://mail.google.com/mail/?authuser=alex%40example.com#all/tm1")

    def test_cc_group_and_own_mail_are_silent(self):
        client, w = make()
        w.poll()
        client.add("cc", to="boss@example.com", cc=ME)
        client.add("grp", to="dev-team@example.com")
        client.add("own", frm=f"Me <{ME}>", to=ME)
        self.assertEqual(w.poll().alerts, [])

    def test_only_first_invitations_are_left_to_the_calendar_banner(self):
        client, w = make()
        w.skip_invites = lambda: True  # calendar invite alerts running
        w.poll()
        for mid, subject in [("new_g", "Invitation: Sprint review @ Tue 2 Dec 10:00"),
                             ("new_o", "Quarterly business review"),  # Outlook: plain title
                             ("upd", "Updated invitation: Sprint review"),
                             ("can", "Canceled event: Sprint review"),
                             ("acc", "Accepted: Design sync"),
                             ("fwd", "Fwd: Invitation: Offsite")]:
            client.add(mid, subject=subject, ics=True)
        client.add("plain", subject="Invitation to the offsite (no .ics)")
        self.assertEqual(sorted(a.group for a in w.poll().alerts),
                         ["mail:acc", "mail:can", "mail:fwd", "mail:plain", "mail:upd"])
        self.assertEqual(w.unread_count, 5)  # first invitations are not unread email either

    def test_meeting_titles_that_start_with_an_answer_word_are_still_invitations(self):
        for subject in ("Updated roadmap review", "Accepted proposals review", "Declined transactions triage",
                        "Re-org planning", "Tentative plan for Q3"):
            with self.subTest(subject=subject):
                self.assertTrue(is_new_invitation(subject))
        self.assertFalse(is_new_invitation("Tentatively accepted: Design sync"))
        self.assertFalse(is_new_invitation("Updated: Design sync"))  # Outlook update

    def test_persistent_ics_lookup_failure_falls_back_to_plain_email(self):
        client, w = make()
        w.skip_invites = lambda: True
        w.poll()
        client.add("new_g", subject="Invitation: Sprint review", ics=True)
        client.ics_error = ApiError(503, "UNAVAILABLE")
        for _ in range(w.INVITE_LOOKUP_TRIES - 1):
            self.assertEqual(w.poll().alerts, [])  # retried
        self.assertEqual([a.group for a in w.poll().alerts], ["mail:new_g"])  # then shown as email

    def test_gateway_tags_do_not_hide_updates(self):
        self.assertFalse(is_new_invitation("[External] Updated invitation: Sprint review"))
        self.assertFalse(is_new_invitation("[EXT] [Bank] Canceled: Weekly sync"))
        self.assertFalse(is_new_invitation("EXT: Accepted: Design sync"))
        self.assertTrue(is_new_invitation("[External] Invitation: Sprint review"))
        self.assertTrue(is_new_invitation("  Quarterly business review"))

    def test_invites_alert_as_email_when_calendar_alerts_are_off(self):
        client, w = make()  # skip_invites defaults to False
        w.poll()
        client.add("new_g", subject="Invitation: Sprint review", ics=True)
        self.assertEqual([a.group for a in w.poll().alerts], ["mail:new_g"])
        self.assertFalse(any("filename:ics" in q for q in client.queries))  # no extra call

    def test_ics_lookup_only_when_it_can_matter_and_retried_on_failure(self):
        client, w = make()
        w.skip_invites = lambda: True
        w.poll()
        client.queries.clear()
        w.poll()
        client.add("cc_only", to="boss@example.com", cc=ME)  # new, but not addressed to me
        client.add("upd", subject="Updated invitation: Sprint review", ics=True)  # an update alerts anyway
        self.assertEqual([a.group for a in w.poll().alerts], ["mail:upd"])
        self.assertFalse(any("filename:ics" in q for q in client.queries))  # no extra call needed
        client.add("new_g", subject="Invitation: Sprint review", ics=True)
        client.ics_error = ApiError(503, "UNAVAILABLE")
        self.assertEqual(w.poll().error.status, 503)
        client.ics_error = None
        self.assertEqual(w.poll().alerts, [])  # classified on retry: left to the calendar
        client.calls = 0
        self.assertEqual(w.poll().alerts, [])
        self.assertEqual(client.calls, 0)  # handled once, not fetched again

    def test_mail_to_an_alias_counts(self):
        client = FakeMail()
        client.aliases = {"adoe@example.com"}
        conf = dict(DEFAULTS)
        w = MailWatcher(client, conf, ME)
        w.poll()
        client.add("al", to="adoe@example.com")
        client.add("own", frm="Alex <adoe@example.com>", to=ME)
        self.assertEqual([a.group for a in w.poll().alerts], ["mail:al"])

    def test_cc_switch(self):
        client, w = make(email_include_cc=True)
        w.poll()
        client.add("cc", to="boss@example.com", cc=ME)
        self.assertEqual(len(w.poll().alerts), 1)

    def test_each_mail_alerts_once(self):
        client, w = make()
        w.poll()
        client.add("m1")
        self.assertEqual(len(w.poll().alerts), 1)
        client.calls = 0
        self.assertEqual(w.poll().alerts, [])
        self.assertEqual(client.calls, 0)  # nothing new: no metadata calls

    def test_read_or_archived_clears_banner(self):
        client, w = make()
        w.poll()
        client.add("m1")
        w.poll()
        client.read("m1")
        result = w.poll()
        self.assertEqual(result.cleared, ["mail:m1"])
        self.assertEqual(w.unread_count, 0)

    def test_still_unread_but_pushed_off_the_list_is_kept(self):
        client, w = make()
        w.poll()
        client.add("m1")
        w.poll()
        client.inbox.remove("m1")  # labels still INBOX + UNREAD
        self.assertEqual(w.poll().cleared, [])
        self.assertEqual(w.unread_count, 1)

    def test_clear_checks_are_capped_and_spaced_out(self):
        client, w = make(readstate_every_polls=2)
        w.poll()  # poll 1: seed
        for i in range(8):
            client.add(f"m{i}")
        w.poll()  # poll 2: alerts for 8, clear check finds nothing gone
        for i in range(8):
            client.inbox.remove(f"m{i}")  # pushed off the list, still unread
        client.label_calls = 0
        w.poll()  # poll 3: not a check poll
        self.assertEqual(client.label_calls, 0)
        w.poll()  # poll 4: check poll, capped
        self.assertEqual(client.label_calls, MailWatcher.CLEAR_CHECKS_PER_POLL)

    def test_capped_clear_check_rotates_so_every_read_mail_clears(self):
        client, w = make()
        w.poll()
        for i in range(8):
            client.add(f"m{i}")
        w.poll()
        for i in range(8):
            client.inbox.remove(f"m{i}")  # all pushed off the newest-50 list, still unread
        client.meta["m7"]["labelIds"] = ["INBOX"]  # then m7 is read
        cleared = w.poll().cleared + w.poll().cleared  # two capped checks cover all 8
        self.assertEqual(cleared, ["mail:m7"])
        self.assertEqual(w.unread_count, 7)

    def test_throttling_is_reported_for_back_off(self):
        client, w = make()
        w.poll()
        client.add("m1")
        client.error = ApiError(429, "RATE", retry_after=30)
        self.assertEqual(w.poll().error.status, 429)

    def test_transient_error_retries_next_poll(self):
        client, w = make()
        w.poll()
        client.add("m1")
        client.error = ApiError(429, "RATE")
        self.assertEqual(w.poll().alerts, [])
        client.error = None
        self.assertEqual(len(w.poll().alerts), 1)
        client.error = ApiError(429, "RATE")  # a second failed attempt must not leave stale state
        client.add("m2")
        w.poll()
        client.error = None
        self.assertEqual([a.group for a in w.poll().alerts], ["mail:m2"])

    def test_preview_off(self):
        client, w = make(show_text={**DEFAULTS["show_text"], "mail": False})
        w.poll()
        client.add("m1", subject="Secret")
        self.assertEqual(w.poll().alerts[0].body, "New email")

    def test_gmail_url_escapes(self):
        self.assertEqual(gmail_url("abc", "a+b@x.com"), "https://mail.google.com/mail/?authuser=a%2Bb%40x.com#all/abc")


if __name__ == "__main__":
    unittest.main()
