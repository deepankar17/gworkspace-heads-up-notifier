"""Calendar alerts: meeting reminders and new invites, from the primary Google Calendar.

* Reminders: every timed event (declined ones too; all-day, out-of-office, focus time and
  working-location entries are not meetings) gets a banner N minutes before it starts
  (default 10 and 1). The later reminder replaces the earlier banner; the banner closes
  when the meeting ends or is cancelled. Click opens the Meet link, else the event.
* Invites: an event that newly appears with your answer still open ("needsAction") and
  someone else as organiser gets one "New invite" banner. It closes once you answer, or
  when the meeting is over.

Cost: Google is asked at most once per `calendar_refresh_seconds` (default 60): one call
for the meetings coming up and one events.list(updatedMin=last check) for new invites.
Reminders in between are worked out from the cached list on every poll. Every call asks
for your own attendee entry only (maxAttendees=1), not the whole guest list.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlsplit

from .chat_client import ApiBase, ApiError
from .launcher import CALENDAR_HOME
from .watcher import Alert, PollResult, SeenIds, clip, meeting_lead, parse_ts, to_iso

log = logging.getLogger(__name__)

CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
GROUP_PREFIX = "cal:"
NOT_MEETINGS = {"outOfOffice", "focusTime", "workingLocation", "birthday"}
_FIELDS = ("nextPageToken,items(id,status,updated,summary,start,end,htmlLink,hangoutLink,location,eventType,"
           "recurrence,organizer(email,displayName,self),attendees(self,responseStatus))")
_INVITE_FIELDS = "nextPageToken,items(id,status,end,recurrence,organizer(self),attendees(self,responseStatus))"
# maxAttendees=1 still returns your own entry (with responseStatus): all the code reads.
_COMMON = {"maxAttendees": 1, "maxResults": 250}


class CalendarClient(ApiBase):
    def upcoming(self, start: str, end: str, max_pages: int = 3) -> list[dict]:
        """Instances overlapping start..end (recurring series expanded)."""
        return self._paged(CALENDAR, {**_COMMON, "timeMin": start, "timeMax": end, "singleEvents": "true",
                                      "orderBy": "startTime", "fields": _FIELDS}, "items", max_pages)

    CHANGES_MAX_PAGES = 3

    def changed_since(self, updated_min: str) -> tuple[list[dict], bool]:
        """Events created or changed since updated_min (series, not instances), oldest
        change first, and whether more were left after CHANGES_MAX_PAGES pages."""
        return self._pages(CALENDAR, {**_COMMON, "updatedMin": updated_min, "showDeleted": "true",
                                      "orderBy": "updated", "fields": _FIELDS}, "items",
                           self.CHANGES_MAX_PAGES)

    def pending_invites(self, start: str, end: str) -> list[dict]:
        """Series and one-offs in the range, minimal fields: to remember invites already open."""
        return self._paged(CALENDAR, {**_COMMON, "timeMin": start, "timeMax": end,
                                      "fields": _INVITE_FIELDS}, "items", 4)


def series_id(event_id: str) -> str:
    """Instances of a recurring meeting ("abc_20261201T050000Z") share the series id ("abc")."""
    return event_id.split("_", 1)[0]


def _start(event: dict) -> datetime | None:
    return parse_ts((event.get("start") or {}).get("dateTime"))  # all-day events have only "date"


def _end(event: dict) -> datetime | None:
    """End of a timed or all-day event, always timezone-aware."""
    end = event.get("end") or {}
    if end.get("dateTime"):
        return parse_ts(end["dateTime"])
    day = parse_ts(end.get("date"))
    return day.replace(tzinfo=timezone.utc) if day and day.tzinfo is None else day


def is_meeting(event: dict) -> bool:
    return (event.get("status") != "cancelled" and _start(event) is not None
            and event.get("eventType", "default") not in NOT_MEETINGS)


def my_response(event: dict) -> str | None:
    for attendee in event.get("attendees") or []:
        if attendee.get("self"):
            return attendee.get("responseStatus")
    return None


def is_open_invite(event: dict) -> bool:
    organizer = event.get("organizer") or {}
    return (event.get("status") != "cancelled" and not organizer.get("self")
            and my_response(event) == "needsAction")


def event_page(event: dict) -> str:
    """The event in Google Calendar. The API's htmlLink is on www.google.com, which the
    launcher (rightly) does not open, so the link is rebuilt on calendar.google.com."""
    eid = (parse_qs(urlsplit(event.get("htmlLink") or "").query).get("eid") or [""])[0]
    return f"{CALENDAR_HOME}calendar/event?eid={quote(eid, safe='')}" if eid else CALENDAR_HOME


def join_url(event: dict) -> str:
    """Meet link if the event has one, else the event page in Google Calendar (which shows
    any Zoom/Teams link too). Third-party links are never opened directly: event fields are
    written by other people, and only Google hosts pass the launcher's checks."""
    if event.get("hangoutLink"):
        return event["hangoutLink"]
    return event_page(event)


def _when(event: dict, with_day: bool) -> str:
    start = _start(event)
    if start is None:
        return "All day"
    text = start.astimezone().strftime("%a %d %b, %H:%M" if with_day else "%H:%M")
    end = parse_ts((event.get("end") or {}).get("dateTime"))
    if end is not None:
        text += "–" + end.astimezone().strftime("%H:%M")
    return text


class CalendarWatcher:
    SEED_DAYS = 366
    MAX_FETCH_BACKOFF = 300.0

    # Read from the shared settings each time, so a change in Settings applies at once.
    @property
    def minutes(self) -> list[int]:
        return self.cfg["calendar_reminder_minutes"]  # validated: non-empty, largest first

    @property
    def refresh(self) -> timedelta:
        return timedelta(seconds=int(self.cfg["calendar_refresh_seconds"]))

    @property
    def window(self) -> timedelta:
        """Fetch far enough ahead that the next refresh is due before the window runs out."""
        return timedelta(minutes=self.minutes[0]) + 2 * self.refresh + timedelta(minutes=1)

    def __init__(self, client: CalendarClient, cfg: dict, clock=time.time):
        self.c = client
        self.cfg = cfg
        self.clock = clock
        self.events: dict[str, dict] = {}  # upcoming meetings by instance id
        self._next_fetch: datetime | None = None
        self._fetch_delay = 0.0  # own back-off: reminders keep running from the cache meanwhile
        # (event id, start) -> smallest reminder shown, in minutes; pruned once long past
        self.shown: dict[tuple[str, datetime], int] = {}
        self.showing: dict[str, tuple[datetime, datetime]] = {}  # event id -> (start, end) of its banner
        self.invited = SeenIds(5000)  # series ids of open invites already known or alerted
        self.open_invites: dict[str, datetime | None] = {}  # alerted series id -> meeting end
        self._checked: str | None = None  # updatedMin of the next invite check (None: not seeded)

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    def poll(self) -> PollResult:
        """Ask Google when a refresh is due; work out reminders from the cache on every call.
        A failing fetch backs off on its own and never stops the reminders already known;
        only a real refusal (401/403) is raised, so the app can turn calendar alerts off."""
        now = self._now()
        result = PollResult()
        refreshed = False
        if self._next_fetch is None or now >= self._next_fetch:
            try:
                fresh = self.c.upcoming(to_iso(now - timedelta(minutes=1)), to_iso(now + self.window))
                self.events = {e["id"]: e for e in fresh if is_meeting(e)}
                refreshed = True
                if self.cfg["calendar_invites"]:
                    self._invites(now, result)
                self._fetch_delay = 0.0
                self._next_fetch = now + self.refresh
            except ApiError as exc:
                if exc.refused:
                    raise
                self._fetch_delay = min(self.MAX_FETCH_BACKOFF, max(
                    exc.retry_after or 0, (self._fetch_delay or self.refresh.total_seconds() / 2) * 2))
                self._next_fetch = now + timedelta(seconds=self._fetch_delay)
                log.info("calendar fetch failed (%s); retry in %.0f s, reminders continue from cache",
                         exc.status, self._fetch_delay)
        self._reminders(now, refreshed, result)
        return result

    def next_due(self) -> float | None:
        """Seconds until the next reminder, banner close or fetch is due (the poller wakes
        then, so a long back-off elsewhere never makes a reminder late)."""
        now = self._now()
        times = [t for t in (self._next_fetch,) if t is not None]
        times += [end for _, end in self.showing.values()]
        for event_id, event in self.events.items():
            start = _start(event)
            shown = self.shown.get((event_id, start), float("inf"))
            times += [start - timedelta(minutes=m) for m in self.minutes if m < shown]
        future = [(t - now).total_seconds() for t in times if t > now]
        return min(future) if future else None

    # ---------------------------------------------------------------- reminders

    def _reminders(self, now: datetime, refreshed: bool, result: PollResult) -> None:
        if refreshed:  # a meeting moved while its banner is up: that banner is out of date
            for event_id, (start, _end) in list(self.showing.items()):
                event = self.events.get(event_id)
                if event is not None and _start(event) != start:
                    del self.showing[event_id]
                    result.cleared.append(GROUP_PREFIX + event_id)
        for event_id, event in self.events.items():
            start = _start(event)
            if start <= now - timedelta(minutes=1):
                continue
            due = [m for m in self.minutes if start - timedelta(minutes=m) <= now]
            if not due:
                continue
            minutes, key = min(due), (event_id, start)
            if minutes >= self.shown.get(key, minutes + 1):
                continue  # this one, or a later one, was shown already
            self.shown[key] = minutes  # an earlier reminder never shows after a later one
            group = GROUP_PREFIX + event_id
            if event_id in self.showing and group not in result.cleared:
                result.cleared.append(group)  # the 1-minute banner replaces the 10-minute one
            end = parse_ts((event.get("end") or {}).get("dateTime")) or start + timedelta(minutes=30)
            self.showing[event_id] = (start, max(end, start + timedelta(minutes=5)))  # zero-length events
            result.alerts.append(self._reminder(event, start, now, group))
        # Close reminder banners once the meeting is over, or (after a fresh fetch) gone.
        for event_id, (_start_at, end) in list(self.showing.items()):
            if now >= end or (refreshed and event_id not in self.events):
                del self.showing[event_id]
                group = GROUP_PREFIX + event_id
                if group not in result.cleared:
                    result.cleared.append(group)
        if refreshed:  # forget reminders of meetings long past
            cutoff = now - timedelta(hours=12)
            self.shown = {key: m for key, m in self.shown.items() if key[1] >= cutoff}

    def _summary(self, event: dict) -> str:
        """The meeting's name, or a plain word when calendar text is turned off (shared screens)."""
        if not self.cfg["show_text"]["calendar"]:
            return "Meeting"
        return event.get("summary") or "(no title)"

    def _reminder(self, event: dict, start: datetime, now: datetime, group: str) -> Alert:
        left = max(0, round((start - now).total_seconds() / 60))
        lead = meeting_lead(start.timestamp(), now.timestamp())
        summary = self._summary(event)
        extra = "Google Meet" if event.get("hangoutLink") else (event.get("location") or "")
        if my_response(event) == "declined":
            extra = (extra + " · " if extra else "") + "you declined"
        body = _when(event, with_day=False) + (f" · {extra}" if extra else "")
        return Alert(source="calendar", group=group, title=clip(f"{lead}: {summary}", 120),
                     body=clip(body), url=join_url(event), message=f"{group}#{left}",
                     starts_at=start.timestamp())

    # ---------------------------------------------------------------- invites

    def _invites(self, now: datetime, result: PollResult) -> None:
        if self._checked is None:
            # Invites already waiting are not "new": remember them, so an organiser editing
            # one later (common when most invites stay unanswered) does not raise a banner.
            for event in self.c.pending_invites(to_iso(now), to_iso(now + timedelta(days=self.SEED_DAYS))):
                if is_open_invite(event):
                    self.invited.add(series_id(event["id"]))
            self._checked = to_iso(now - timedelta(seconds=30))
            log.info("watching calendar: %d meetings in the next %d min, %d pending invites at start",
                     len(self.events), int(self.window.total_seconds() // 60), len(self.invited))
            return
        try:
            changed, more = self.c.changed_since(self._checked)
        except ApiError as exc:
            if exc.status != 410:
                raise
            # Google refuses a checkpoint that is too old (e.g. after a long sleep): start over.
            log.info("calendar change check reset (410); re-reading pending invites")
            self._checked = None
            return
        if more:  # more waiting: resume after the last one read (oldest first)
            self._checked = max((e.get("updated") or "" for e in changed), default="") or self._checked
        else:
            self._checked = to_iso(now - timedelta(seconds=30))  # overlap: nothing slips between checks
        for event in changed:
            if not event.get("id"):
                continue
            event_id = series_id(event["id"])
            group = GROUP_PREFIX + "invite:" + event_id
            if is_open_invite(event):
                end = _end(event)
                if not event.get("recurrence") and end is not None and end < now:
                    continue  # a past one-off meeting touched again is not worth a banner
                if self.invited.add(event_id):
                    # A series (or one changed occurrence of it) stays open until answered:
                    # one occurrence ending does not close the invite for the whole series.
                    series = bool(event.get("recurrence")) or event_id != event["id"]
                    self.open_invites[event_id] = None if series else end
                    result.alerts.append(self._invite(event, group))
            elif event_id in self.open_invites:  # answered, cancelled or removed
                del self.open_invites[event_id]
                result.cleared.append(group)
        for event_id, end in list(self.open_invites.items()):  # meeting over: banner is moot
            if end is not None and end < now:
                del self.open_invites[event_id]
                result.cleared.append(GROUP_PREFIX + "invite:" + event_id)

    def _invite(self, event: dict, group: str) -> Alert:
        organizer = event.get("organizer") or {}
        who = organizer.get("displayName") or organizer.get("email") or "someone"
        # A series' own start can be months back: say "Recurring" instead of an old date.
        when = "Recurring meeting" if event.get("recurrence") else _when(event, with_day=True)
        return Alert(source="calendar", group=group,
                     title=clip(f"New invite: {self._summary(event)}", 120),
                     body=clip(f"{when} · from {who}"),
                     url=event_page(event), message=group)
