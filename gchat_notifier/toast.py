"""Native Windows toast notifications through WinRT, under our own registered app id."""

from __future__ import annotations

import hashlib
import logging
import re
from xml.sax.saxutils import escape, quoteattr

log = logging.getLogger(__name__)

_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _clean(text: str) -> str:
    return _BAD_XML.sub("", text or "")


def _short(key: str) -> str:
    """Toast tag/group are limited to 64 chars; hash so any Chat resource name fits."""
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:32]


def toast_xml(title: str, body: str, launch: str, sound: bool) -> str:
    audio = '<audio src="ms-winsoundevent:Notification.IM"/>' if sound else '<audio silent="true"/>'
    launch_attr = quoteattr(_clean(launch))
    return (
        f'<toast activationType="protocol" launch={launch_attr}>'
        '<visual><binding template="ToastGeneric">'
        f'<text hint-maxLines="1">{escape(_clean(title))}</text>'
        f'<text>{escape(_clean(body))}</text>'
        '</binding></visual>'
        f'<actions><action content="Open" activationType="protocol" arguments={launch_attr}/></actions>'
        f'{audio}</toast>'
    )


class Toaster:
    def __init__(self, aumid: str):
        from winrt.windows.ui.notifications import ToastNotificationManager

        self._aumid = aumid
        self._manager = ToastNotificationManager
        self._notifier = ToastNotificationManager.create_toast_notifier(aumid)

    def show(self, title: str, body: str, launch: str, group: str, tag: str, sound: bool = True,
             popup: bool = True) -> None:
        """popup=False files the alert silently in the notification centre (no banner)."""
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import ToastNotification

        doc = XmlDocument()
        doc.load_xml(toast_xml(title, body, launch, sound))
        note = ToastNotification(doc)
        note.group = _short(group)
        note.tag = _short(tag)
        note.suppress_popup = not popup
        self._notifier.show(note)

    def clear_group(self, group: str) -> None:
        """Remove a space's alerts from the notification centre once it has been read."""
        try:
            self._manager.history.remove_group(_short(group), self._aumid)
        except Exception as exc:  # older Windows builds, or nothing to remove
            log.debug("clear_group failed: %s", exc)
