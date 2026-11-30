"""Email alerts: new unread Inbox mail that has you in the To line.

One poll = one messages.list call (unread Inbox, already filtered by Gmail to mail
addressed to you). Only messages not seen before get a metadata call (From/To/Cc/Subject
+ Gmail's snippet), and the exact To check runs on those headers. While calendar invite
alerts run, new mail is also matched against the .ics list (one more call, only when new
mail arrived) so a first invitation alerts once, as a calendar banner. The notifier never
changes anything in the mailbox; reading or archiving the email elsewhere clears it here.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from email.utils import getaddresses, parseaddr
from urllib.parse import quote

from .chat_client import ApiBase, ApiError
from .watcher import Alert, PollResult, SeenIds, clip

log = logging.getLogger(__name__)

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GROUP_PREFIX = "mail:"

# Calendar emails (they carry an .ics file) that still alert as email while calendar invite
# alerts run: they say something the "New invite" banner does not (Google and Outlook wording).
# The colon forms keep a meeting simply titled "Updated roadmap" or "Accepted proposals
# review" from looking like an answer.
_NOT_NEW_INVITE = ("updated:", "updated invitation", "canceled:", "canceled event", "cancelled:",
                   "cancelled event", "invitation canceled", "accepted:", "declined:", "tentative:",
                   "tentatively accepted", "proposed new time", "new time proposed", "re:", "fw:", "fwd:")


# Tags mail gateways put in front of subjects: "[External] ", "[EXT] ", "EXT: ", "External: "
_GATEWAY_TAGS = re.compile(r"^\s*(?:\[[^\]]{0,40}\]\s*|(?:ext|external)\s*:\s*)+", re.IGNORECASE)


def is_new_invitation(subject: str) -> bool:
    """For a calendar email: a first invitation ("Invitation: ..." or Outlook's plain title),
    not an update, cancellation, answer or forward (gateway tags such as "[External]" ignored)."""
    return not _GATEWAY_TAGS.sub("", subject or "").strip().lower().startswith(_NOT_NEW_INVITE)


class MailClient(ApiBase):
    def unread_inbox_ids(self, query: str, limit: int = 50) -> list[str]:
        data = self._get(f"{GMAIL}/messages",
                         {"labelIds": ["INBOX", "UNREAD"], "q": query, "maxResults": limit,
                          "includeSpamTrash": "false", "fields": "messages(id)"})
        return [m["id"] for m in data.get("messages", [])]

    def metadata(self, message_id: str) -> dict:
        return self._get(f"{GMAIL}/messages/{message_id}",
                         {"format": "metadata", "metadataHeaders": ["From", "To", "Cc", "Subject"],
                          "fields": "id,threadId,snippet,payload/headers"})

    def send_as_addresses(self) -> set[str]:
        """Your address plus any aliases you can send as (Gmail's to:me matches these too)."""
        data = self._get(f"{GMAIL}/settings/sendAs", {"fields": "sendAs(sendAsEmail)"})
        return {s["sendAsEmail"].lower() for s in data.get("sendAs", []) if s.get("sendAsEmail")}

    def labels(self, message_id: str) -> set[str]:
        data = self._get(f"{GMAIL}/messages/{message_id}", {"format": "minimal", "fields": "labelIds"})
        return set(data.get("labelIds") or [])


def _headers(meta: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in (meta.get("payload") or {}).get("headers") or []:
        out.setdefault(h.get("name", "").lower(), h.get("value", ""))
    return out


def _addresses(value: str) -> set[str]:
    return {addr.strip().lower() for _, addr in getaddresses([value or ""]) if addr}


def gmail_url(thread_id: str, account: str) -> str:
    return f"https://mail.google.com/mail/?authuser={quote(account)}#all/{quote(thread_id)}"


class MailWatcher:
    SEED_MAX = 20
    CLEAR_CHECKS_PER_POLL = 5
    INVITE_LOOKUP_TRIES = 3  # then alert invitations as plain email rather than stall all mail

    def __init__(self, client: MailClient, cfg: dict, my_email: str,
                 skip_invites: Callable[[], bool] = lambda: False):
        self.c = client
        self.cfg = cfg
        self.me = my_email.lower()
        self.addresses = {self.me}  # plus send-as aliases, fetched on the first poll
        self.started = False
        self.polls = 0
        self._seen = SeenIds()
        # Message ids still unread in the Inbox, oldest-checked first (an ordered set, so the
        # capped clear check rotates through all of them).
        self.alerted: dict[str, None] = {}
        # True while calendar invite alerts run (asked on every poll): a first invitation email
        # then gets the calendar banner only; updates, cancellations and answers still alert.
        self.skip_invites = skip_invites
        self._invite_lookup_failures = 0

    @property
    def query(self) -> str:
        """Gmail narrows the list on its side; addressed_to_me() is the exact check."""
        return ("{to:me cc:me}" if self.cfg["email_include_cc"] else "to:me") + " -from:me"

    def _invite_mail(self) -> set[str]:
        """Ids of waiting mail with an .ics file. A transient error is raised (the caller
        retries next poll) up to INVITE_LOOKUP_TRIES times in a row; after that, or on any
        other error, invites cannot be told apart and all mail alerts as email."""
        try:
            ids = set(self.c.unread_inbox_ids(self.query + " filename:ics"))
        except ApiError as exc:
            self._invite_lookup_failures += 1
            if exc.transient and self._invite_lookup_failures < self.INVITE_LOOKUP_TRIES:
                raise
            log.info("cannot tell invitation emails apart (%s); alerting them as email", exc.status)
            return set()
        self._invite_lookup_failures = 0
        return ids

    def _counts_as_email(self, message_id: str, headers: dict[str, str], invite_mail) -> bool:
        """Addressed to me, and not a first invitation left to the calendar banner.
        invite_mail() is only asked (one Gmail call per poll) when it can matter."""
        if not self.addressed_to_me(headers):
            return False
        if not self.skip_invites() or not is_new_invitation(headers.get("subject", "")):
            return True
        if message_id in invite_mail():
            log.debug("invitation email %s left to the calendar banner", message_id)
            return False
        return True

    def _lazy_invite_mail(self):
        cache: list[set[str]] = []

        def get() -> set[str]:
            if not cache:
                cache.append(self._invite_mail())
            return cache[0]
        return get

    @property
    def unread_count(self) -> int:
        return len(self.alerted)

    def addressed_to_me(self, headers: dict[str, str]) -> bool:
        if parseaddr(headers.get("from", ""))[1].lower() in self.addresses:
            return False  # my own mail (sent to myself, or a copy)
        targets = _addresses(headers.get("to", ""))
        if self.cfg["email_include_cc"]:
            targets |= _addresses(headers.get("cc", ""))
        return bool(self.addresses & targets)

    def _alert(self, message_id: str, meta: dict, headers: dict[str, str]) -> Alert:
        name, addr = parseaddr(headers.get("from", ""))
        subject = clip(headers.get("subject")) or "(no subject)"
        if self.cfg["show_text"]["mail"]:
            snippet = clip(html.unescape(meta.get("snippet") or ""))
            body = clip(f"{subject} — {snippet}" if snippet else subject)
        else:
            body = "New email"
        group = GROUP_PREFIX + message_id
        # The Gmail icon and label mark it as email, so the title is just the sender.
        return Alert(source="mail", group=group, title=name or addr or "Someone", body=body,
                     url=gmail_url(meta.get("threadId") or message_id, self.me), message=group)

    def poll(self) -> PollResult:
        ids = self.c.unread_inbox_ids(self.query)
        self.polls += 1
        result = PollResult()
        if not self.started:
            self.started = True
            try:
                self.addresses |= self.c.send_as_addresses()
            except ApiError as exc:
                log.info("send-as aliases unavailable (%s); matching the main address only", exc.status)
            for message_id in ids:
                self._seen.add(message_id)
            invite_mail = self._lazy_invite_mail()
            for message_id in ids[: self.SEED_MAX]:  # count what is already waiting
                try:
                    meta = self.c.metadata(message_id)
                    if self._counts_as_email(message_id, _headers(meta), invite_mail):
                        self.alerted[message_id] = None
                except ApiError as exc:
                    if exc.transient:
                        break
            log.info("watching Inbox, %d unread addressed to you at start", len(self.alerted))
            return result

        invite_mail = self._lazy_invite_mail()
        for message_id in reversed(ids):  # oldest first, so banners stack in arrival order
            if not self._seen.add(message_id):
                continue
            try:
                meta = self.c.metadata(message_id)
                headers = _headers(meta)
                if self._counts_as_email(message_id, headers, invite_mail):
                    self.alerted[message_id] = None
                    result.alerts.append(self._alert(message_id, meta, headers))
            except ApiError as exc:
                if exc.transient:
                    self._seen.forget(message_id)  # retry next poll
                    result.error = exc  # lets the app back off while Gmail throttles
                    break

        if self.polls % self.cfg["readstate_every_polls"] == 0:
            result.cleared += self._cleared(set(ids))
        return result

    def _cleared(self, current: set[str]) -> list[str]:
        """Alerted mail gone from the unread list: read, archived or deleted -> clear it.
        Mail merely pushed below the newest 50 is still unread and stays."""
        cleared = []
        gone = [m for m in self.alerted if m not in current]
        for message_id in gone[: self.CLEAR_CHECKS_PER_POLL]:
            try:
                labels = self.c.labels(message_id)
            except ApiError as exc:
                if exc.transient:
                    break
                labels = set()  # deleted
            del self.alerted[message_id]
            if {"INBOX", "UNREAD"} <= labels:
                self.alerted[message_id] = None  # still unread: back of the queue
            else:
                cleared.append(GROUP_PREFIX + message_id)
        return cleared
