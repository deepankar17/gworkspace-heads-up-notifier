"""Thin REST wrapper over the Google Chat and People APIs (user authentication)."""

from __future__ import annotations

from typing import Any

import requests
from google.auth.exceptions import RefreshError, TransportError

CHAT = "https://chat.googleapis.com/v1"
PEOPLE = "https://people.googleapis.com/v1"
USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
OFFLINE = 0  # ApiError.status for network failures (no HTTP response at all)
MESSAGE_PAGE_SIZE, MESSAGE_MAX_PAGES = 100, 3


# Google signals throttling on some APIs (Calendar, Gmail) as 403 with one of these reasons.
RATE_LIMIT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"}


class ApiError(Exception):
    def __init__(self, status: int, detail: str, retry_after: float | None = None, reason: str = ""):
        super().__init__(f"HTTP {status}: {detail}" if status else f"offline: {detail}")
        self.status = status
        self.detail = detail
        self.retry_after = retry_after
        self.reason = reason  # Google's error.errors[0].reason, e.g. "rateLimitExceeded"

    @property
    def transient(self) -> bool:
        return (self.status in (OFFLINE, 429) or self.status >= 500
                or (self.status == 403 and self.reason in RATE_LIMIT_REASONS))

    @property
    def refused(self) -> bool:
        """Access denied for real (not throttling): retrying will not help."""
        return self.status in (401, 403) and not self.transient


def _detail(resp) -> tuple[str, str]:
    """(status + message, first error reason) from a Google error response."""
    try:
        err = resp.json().get("error", {})
        reason = ((err.get("errors") or [{}])[0] or {}).get("reason", "")
        return f"{err.get('status', '')} {err.get('message', '')}".strip()[:300], reason
    except (ValueError, AttributeError):
        return resp.text[:300], ""


def _retry_after(resp) -> float | None:
    value = resp.headers.get("Retry-After")
    try:
        return float(value) if value else None
    except ValueError:
        return None


class ApiBase:
    def __init__(self, session):
        self._s = session  # google.auth.transport.requests.AuthorizedSession

    def _get(self, url: str, params: dict | None = None) -> dict[str, Any]:
        """One GET. Network drops and retryable token-refresh failures become a transient
        ApiError, so callers keep what they already collected and retry next poll. A token
        Google rejects outright stays a RefreshError (the user must sign in again)."""
        try:
            resp = self._s.get(url, params=params, timeout=30)
        except RefreshError as exc:
            if getattr(exc, "retryable", False):
                raise ApiError(OFFLINE, "token refresh failed, will retry") from exc
            raise
        except (requests.RequestException, TransportError) as exc:
            raise ApiError(OFFLINE, exc.__class__.__name__) from exc
        if resp.status_code >= 400:
            detail, reason = _detail(resp)
            raise ApiError(resp.status_code, detail, _retry_after(resp), reason)
        return resp.json() if resp.content else {}

    def _pages(self, url: str, params: dict[str, Any], key: str, max_pages: int) -> tuple[list[dict], bool]:
        """Up to max_pages pages; also whether more were left unread (a nextPageToken remained).
        Page size alone does not tell: Google may return short pages with more to come."""
        items: list[dict] = []
        params = dict(params)
        for _ in range(max_pages):
            data = self._get(url, params)
            items.extend(data.get(key, []))
            token = data.get("nextPageToken")
            if not token:
                return items, False
            params["pageToken"] = token
        return items, True

    def _paged(self, url: str, params: dict[str, Any], key: str, max_pages: int) -> list[dict]:
        return self._pages(url, params, key, max_pages)[0]


# Only the fields the watcher reads: the full objects for ~800 spaces are several hundred KB.
_SPACE_FIELDS = "nextPageToken,spaces(name,spaceType,displayName,lastActiveTime,spaceUri)"
_MESSAGE_FIELDS = ("nextPageToken,messages(name,sender,createTime,text,threadReply,"
                   "annotations(type,userMention(user(name))),attachment(name),cardsV2(cardId))")


class ChatClient(ApiBase):
    def whoami(self) -> dict:
        """{'sub': numeric account id, 'email': ...}. Chat's users/{id} uses the same id."""
        return self._get(USERINFO)

    def list_spaces(self) -> list[dict]:
        # 20 x 1000 spaces is far beyond any real account
        return self._paged(f"{CHAT}/spaces", {"pageSize": 1000, "fields": _SPACE_FIELDS}, "spaces", 20)

    def list_messages_after(self, space: str, after: str, max_pages: int = MESSAGE_MAX_PAGES) -> list[dict]:
        """Oldest first; at most max_pages * MESSAGE_PAGE_SIZE (the caller resumes from the last)."""
        params = {"pageSize": MESSAGE_PAGE_SIZE, "orderBy": "createTime asc",
                  "filter": f'createTime > "{after}"', "fields": _MESSAGE_FIELDS}
        return self._paged(f"{CHAT}/{space}/messages", params, "messages", max_pages)

    def last_read_time(self, space: str) -> str | None:
        return self._get(f"{CHAT}/users/me/{space}/spaceReadState").get("lastReadTime")

    def notification_setting(self, space: str) -> dict:
        return self._get(f"{CHAT}/users/me/{space}/spaceNotificationSetting")

    def display_name(self, user: str) -> str | None:
        """users/123 -> 'First Last' from the Workspace directory, or None."""
        person_id = user.split("/", 1)[1]
        data = self._get(
            f"{PEOPLE}/people/{person_id}",
            {"personFields": "names",
             "sources": ["READ_SOURCE_TYPE_DOMAIN_CONTACT", "READ_SOURCE_TYPE_PROFILE"]},
        )
        names = data.get("names") or []
        return names[0].get("displayName") if names else None
