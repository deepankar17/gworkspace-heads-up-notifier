"""Entry point of the packaged app (the packaged exe): the same as `python -m gchat_notifier`."""

import sys

from gchat_notifier.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
