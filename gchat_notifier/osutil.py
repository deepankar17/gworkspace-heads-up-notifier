"""The operating-system layer: winutil on Windows, macutil on macOS, under the same names.

Code shared by both systems calls osutil.<name>; Windows-only code (install.py, the Win32
side of popup.py) keeps using winutil directly.
"""

import sys

MAC = sys.platform == "darwin"

if MAC:
    from .macutil import *  # noqa: F401,F403
else:
    from .winutil import *  # noqa: F401,F403
