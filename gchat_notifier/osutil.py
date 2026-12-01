"""The operating-system layer: winutil on Windows, macutil on macOS, under the same names.

Code shared by both systems calls osutil.<name>; Windows-only code (install.py, the Win32
side of popup.py) keeps using winutil directly.
"""

import re

from .config import MAC

if MAC:
    from .macutil import *  # noqa: F401,F403
else:
    from .winutil import *  # noqa: F401,F403


def foreground_matches(title_regex: str) -> bool:
    """True when the active window's title matches (used to spot an open Chat or Gmail window).
    macOS shares other apps' window titles only with Screen Recording permission; without it
    the title is the front app's name ("Google Chat" for the Chat app)."""
    if not title_regex:
        return False
    try:
        return bool(re.search(title_regex, foreground_title()))  # noqa: F405
    except re.error:
        return False
