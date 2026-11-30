"""Decides which new Chat messages deserve an alert and keeps the unread count.

One poll = one spaces.list call. Only spaces whose lastActiveTime moved past our
watermark get a messages.list call, so a quiet account costs one request per poll.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .chat_client import MESSAGE_MAX_PAGES, MESSAGE_PAGE_SIZE, ApiError
from .launcher import CHAT_HOME, chat_url_ok

log = logging.getLogger(__name__)

_FRACTION = re.compile(r"(\.\d{1,6})\d*")
BODY_LIMIT = 240


def parse_ts(value: str | None) -> datetime | None:
    """RFC 3339 from the API (may carry nanoseconds) -> aware datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(_FRACTION.sub(r"\1", value).replace("Z", "+00:00"))
    except ValueError:
        return None


def is_after(a: str | None, b: str | None) -> bool:
    ta, tb = parse_ts(a), parse_ts(b)
    if ta is None:
        return False
    return tb is None or ta > tb


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def clip(text: str | None, limit: int = BODY_LIMIT) -> str:
    """Collapse whitespace and cut to `limit` characters with an ellipsis."""
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class SeenIds:
    """Bounded set of ids already handled, oldest forgotten first."""

    def __init__(self, maxlen: int = 2000):
        self._ids: dict[str, None] = {}  # insertion-ordered set
        self._maxlen = maxlen

    def add(self, item: str) -> bool:
        """True the first time an id is added."""
        if item in self._ids:
            return False
        self._ids[item] = None
        if len(self._ids) > self._maxlen:
            del self._ids[next(iter(self._ids))]
        return True

    def forget(self, item: str) -> None:
        self._ids.pop(item, None)

    def __contains__(self, item: str) -> bool:
        return item in self._ids

    def __len__(self) -> int:
        return len(self._ids)


def meeting_lead(starts_at: float, now: float) -> str:
    """The start of a meeting reminder's title: "In 10 min", "Starting now", "Started 5 min ago"."""
    left = round((starts_at - now) / 60)
    if left > 1:
        return f"In {left} min"
    return "Starting now" if left >= -1 else f"Started {-left} min ago"


@dataclass(frozen=True)
class Alert:
    source: str  # "chat" | "mail" | "calendar": picks label, icon and focus rule
    group: str  # clears together: a Chat space, or one email
    title: str
    body: str
    url: str
    message: str  # unique id, used as the notification tag
    kind: str = ""  # which banner settings apply (config.KINDS); left empty: the same as source
    starts_at: float = 0  # meeting reminders: start time (epoch s), so a banner shown late can say so

    def __post_init__(self):
        if not self.kind:
            object.__setattr__(self, "kind", self.source)  # frozen dataclass


@dataclass
class PollResult:
    alerts: list[Alert] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)  # groups read elsewhere since last check
    error: ApiError | None = None  # transient error that cut this poll short


def space_url(space: dict) -> str:
    uri = space.get("spaceUri") or ""
    if chat_url_ok(uri):
        return uri
    space_id = space["name"].split("/", 1)[1]
    kind = "dm" if space.get("spaceType") == "DIRECT_MESSAGE" else "room"  # group chats use /room/
    return f"{CHAT_HOME}{kind}/{space_id}"


class Watcher:
    SETTING_TTL = 600.0
    NAME_RETRY = 600.0  # after a failed lookup
    NAME_TTL = 86400.0  # names found are refreshed daily (renames)
    FETCH_LIMIT = MESSAGE_PAGE_SIZE * MESSAGE_MAX_PAGES

    def __init__(self, client, cfg: dict, me: str, clock=time.time, my_name: str | None = None):
        self.c = client
        self.cfg = cfg
        self.me = me  # "users/<numeric id>"
        # "@First Last" typed as plain text (no mention tag) still counts as a mention.
        self._my_at = f"@{my_name}".lower() if my_name else None
        self.clock = clock
        self.started_at: str | None = None
        self.listed_at: str | None = None  # time of the last successful spaces.list
        self.polls = 0
        self.space_count = 0
        self.watermark: dict[str, str] = {}
        self.unread: dict[str, str] = {}  # space -> createTime of newest unread message
        self._replied: list[str] = []  # spaces you wrote in during this poll: their alerts are done
        self._seen = SeenIds()
        self._names: dict[str, tuple[float, str | None]] = {}
        self._settings: dict[str, tuple[float, dict | None]] = {}
        self._settings_api = True  # False once Google says the API is not available here

    @property
    def unread_count(self) -> int:
        return len(self.unread)

    # ---------------------------------------------------------------- polling

    def poll(self) -> PollResult:
        listed = to_iso(datetime.fromtimestamp(self.clock(), timezone.utc))
        spaces = self.c.list_spaces()  # errors here propagate: nothing was processed yet
        self.polls += 1
        self.space_count = len(spaces)
        # A space not seen before (you were just added) starts from the previous listing,
        # so its older history does not alert.
        new_space_mark, self.listed_at = self.listed_at, listed
        result = PollResult()
        if self.started_at is None:
            self._first_poll(spaces)
            return result
        for space in spaces:
            try:
                result.alerts.extend(self._check_space(space, new_space_mark or self.started_at))
            except ApiError as exc:
                if not exc.transient:
                    raise
                result.error = exc  # keep alerts found so far; retry the rest next poll
                break
        if result.error is None and self.polls % self.cfg["readstate_every_polls"] == 0:
            result.cleared = self.refresh_read_state()
        result.cleared += [s for s in self._replied if s not in result.cleared]
        self._replied = []
        return result

    def _first_poll(self, spaces: list[dict]) -> None:
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        self.started_at = to_iso(now)
        for space in spaces:
            self.watermark[space["name"]] = space.get("lastActiveTime") or self.started_at
        self._seed_unread(spaces, now)
        log.info("watching %d spaces, %d unread at start", len(spaces), len(self.unread))

    def _check_space(self, space: dict, new_space_mark: str) -> list[Alert]:
        name = space["name"]
        last = space.get("lastActiveTime")
        mark = self.watermark.setdefault(name, new_space_mark)
        if last == mark or not is_after(last, mark):  # equal strings: quiet space, no parsing
            return []
        try:
            messages = self.c.list_messages_after(name, mark)
        except ApiError as exc:
            if exc.transient:
                raise
            log.info("skipping %s: %s", name, exc)
            self.watermark[name] = last
            return []
        # A full fetch means more are waiting: resume after the newest one returned instead of
        # jumping to lastActiveTime, which would skip the most recent (and most relevant) ones.
        newest = mark if len(messages) >= self.FETCH_LIMIT else last
        alerts = []
        for message in messages:
            created = message.get("createTime")
            if is_after(created, newest):
                newest = created
            alert = self._consider(space, message)
            if alert:
                alerts.append(alert)
        self.watermark[name] = newest
        return alerts

    # ---------------------------------------------------------------- decisions

    def _mention(self, message: dict) -> str | None:
        """'me' if the message @mentions this user, 'all' for @all, else None."""
        found = None
        for ann in message.get("annotations") or []:
            if ann.get("type") != "USER_MENTION":
                continue
            user = ((ann.get("userMention") or {}).get("user") or {}).get("name")
            if user == self.me:
                return "me"
            if user == "users/all":
                found = "all"
        if self._my_at and self._my_at in (message.get("text") or "").lower():
            return "me"
        return found

    def _setting(self, space: str) -> dict | None:
        if not (self.cfg["respect_space_settings"] and self._settings_api):
            return None
        now = self.clock()
        cached = self._settings.get(space)
        if cached and cached[0] > now:
            return cached[1]
        try:
            value = self.c.notification_setting(space)
        except ApiError as exc:
            if exc.status in (400, 403, 404, 501):
                # Scope not granted or API not available for this account: stop asking.
                log.info("space notification settings unavailable (%s); alerting for all", exc.status)
                self._settings_api = False
            return None
        self._settings[space] = (now + self.SETTING_TTL, value)
        return value

    def _muted(self, space: str) -> bool:
        setting = self._setting(space) or {}
        return setting.get("muteSetting") == "MUTED" or setting.get("notificationSetting") == "OFF"

    def _wanted(self, space: dict, message: dict, is_dm: bool, mention: str | None) -> bool:
        if self.cfg["alert_on"] == "mentions":
            relevant = (mention == "me"
                        or (mention == "all" and self.cfg["mentions_include_all"])
                        or (is_dm and self.cfg["mentions_include_direct_messages"]))
            # Cheap checks first: the settings lookup is an API call.
            return relevant and not self._muted(space["name"])  # a muted space stays muted
        if self._muted(space["name"]):
            return False
        mode = (self._setting(space["name"]) or {}).get("notificationSetting") or "ALL"
        if mode == "FOR_YOU":
            return is_dm or mention is not None
        if mode == "MAIN_CONVERSATIONS":
            return mention is not None or not message.get("threadReply")
        return True

    def _sender_name(self, sender: dict) -> str:
        if sender.get("displayName"):
            return sender["displayName"]
        user = sender.get("name") or ""
        if not user.startswith("users/"):
            return "Someone"
        now = self.clock()
        cached = self._names.get(user)
        if cached and cached[0] > now:
            return cached[1] or "Someone"
        try:
            name = self.c.display_name(user)
        except ApiError as exc:
            log.debug("name lookup failed for a sender: %s", exc.status)
            name = cached[1] if cached else None  # keep the old name through an outage
        self._names[user] = (now + (self.NAME_TTL if name else self.NAME_RETRY), name)
        return name or "Someone"

    def _body(self, message: dict, show_text: bool) -> str:
        if not show_text:
            return "New message"
        text = clip(message.get("text"), 10 * BODY_LIMIT)
        if not text:
            if message.get("attachment"):
                text = "Sent an attachment"
            elif message.get("cardsV2") or message.get("cards"):
                text = "Sent a card"
            else:
                text = "New message"
        if message.get("threadReply"):
            text = "↳ " + text
        return clip(text)

    def _consider(self, space: dict, message: dict) -> Alert | None:
        message_name = message.get("name")
        if not message_name or not self._seen.add(message_name):
            return None
        sender = message.get("sender") or {}
        if sender.get("name") == self.me:
            # Replying means it has been read: drop it from the count and close its alerts.
            self.unread.pop(space["name"], None)
            if space["name"] not in self._replied:
                self._replied.append(space["name"])
            return None
        if sender.get("type") == "BOT" and not self.cfg["notify_bots"]:
            return None
        kind = space.get("spaceType", "SPACE")
        is_dm = kind == "DIRECT_MESSAGE"
        mention = self._mention(message)
        if not self._wanted(space, message, is_dm, mention):
            return None

        created = message.get("createTime") or self.started_at
        if is_after(created, self.unread.get(space["name"])):
            self.unread[space["name"]] = created

        who = self._sender_name(sender)
        if is_dm:
            title = who
        elif kind == "GROUP_CHAT":
            title = f"{who} (group chat)"
        else:
            title = f"{who} in {space.get('displayName') or 'a space'}"
        if mention is not None and not is_dm:
            title = "@ " + title
        kind = "chat_dm" if is_dm else "chat"
        return Alert(source="chat", group=space["name"], title=title, body=self._body(message, self.cfg["show_text"][kind]),
                     url=space_url(space), message=message_name, kind=kind)

    # ---------------------------------------------------------------- unread count

    def _seed_unread(self, spaces: list[dict], now: datetime) -> None:
        cutoff = now - timedelta(days=int(self.cfg["seed_unread_days"]))
        recent = [(ts, s) for s in spaces
                  if (ts := parse_ts(s.get("lastActiveTime"))) is not None and ts >= cutoff]
        recent.sort(key=lambda pair: pair[0], reverse=True)
        for _, space in recent[: int(self.cfg["seed_unread_max_spaces"])]:
            name = space["name"]
            try:
                read = self.c.last_read_time(name)
            except ApiError as exc:
                if exc.transient:
                    break
                continue
            if not is_after(space["lastActiveTime"], read):
                continue
            if self.cfg["alert_on"] == "mentions":
                newest = self._seed_mention(space, read or to_iso(cutoff))
                if newest:
                    self.unread[name] = newest
                continue
            if space.get("spaceType") != "DIRECT_MESSAGE" and self._muted(name):
                continue
            self.unread[name] = space["lastActiveTime"]

    def _seed_mention(self, space: dict, after: str) -> str | None:
        """Newest unread message in this space that would have alerted, if any."""
        try:
            messages = self.c.list_messages_after(space["name"], after, max_pages=1)
        except ApiError:
            return None
        is_dm = space.get("spaceType") == "DIRECT_MESSAGE"
        newest = None
        for message in messages:
            if (message.get("sender") or {}).get("name") == self.me:
                continue
            if self._wanted(space, message, is_dm, self._mention(message)):
                newest = message.get("createTime") or newest
        return newest

    def refresh_read_state(self, limit: int = 20) -> list[str]:
        """Drop spaces read in Chat since we counted them. Returns the cleared spaces."""
        return self.check_read(list(self.unread)[:limit])[0]

    def check_read(self, spaces: list[str]) -> tuple[list[str], bool]:
        """Ask Google which of these counted spaces you have read up to their newest alert.
        Returns (spaces now read, dropped from the count; True if every space could be asked,
        False if Google became unreachable part way)."""
        cleared: list[str] = []
        for name in spaces:
            newest = self.unread.get(name)
            if newest is None:
                continue  # not counted (any more): nothing to check
            try:
                read = self.c.last_read_time(name)
            except ApiError as exc:
                if exc.transient:
                    return cleared, False
                read = None
                if exc.status in (403, 404):  # left the space or lost access
                    self.unread.pop(name, None)
                    cleared.append(name)
                    continue
            if read and not is_after(newest, read):
                self.unread.pop(name, None)
                cleared.append(name)
            else:
                # Move to the back so a long unread list is checked in rotation.
                self.unread[name] = self.unread.pop(name)
        return cleared, True
