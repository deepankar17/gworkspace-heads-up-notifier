"""Entry point.

pythonw -m gchat_notifier                 run in the tray
pythonw -m gchat_notifier --open URI      handle a click on an alert (registered protocol)
python  -m gchat_notifier --signin        sign in from a terminal
python  -m gchat_notifier --demo          show sample alerts
pythonw -m gchat_notifier --settings      settings window (Google client, sign-in, alerts)
pythonw -m gchat_notifier --about         the same window at its About tab (version, updates)
pythonw -m gchat_notifier --parked        the parked notifications (Park on a banner)
python  -m gchat_notifier --link-client F link a downloaded OAuth client file (checked, then copied)
python  -m gchat_notifier --setup         register for this user (shortcuts, alert name, link handler;
                                          macOS: start at login, done by itself on the first start)
python  -m gchat_notifier --uninstall     undo --setup (--quiet: no questions, --purge: settings too)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import config, launcher, osutil


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gchat_notifier")
    parser.add_argument("--open", metavar="URI")
    parser.add_argument("--signin", action="store_true")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--settings", action="store_true")
    parser.add_argument("--about", action="store_true")
    parser.add_argument("--parked", action="store_true")
    parser.add_argument("--link-client", metavar="FILE", help="link a Desktop-app OAuth client JSON file")
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--no-startup", action="store_true", help="with --setup: no Startup shortcut")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--quiet", action="store_true", help="with --uninstall: no questions")
    parser.add_argument("--purge", action="store_true", help="with --uninstall: also settings and sign-in")
    parser.add_argument("--wait-for", type=int, metavar="PID", help=argparse.SUPPRESS)  # restart
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    if sys.stdout is None:  # no console (pythonw, the packaged app): print() would fail
        # UTF-8: with Windows' default code page a non-ASCII character would crash the print
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    tray = not (args.open is not None or args.signin or args.demo or args.settings or args.about or args.parked
                or args.setup or args.uninstall or args.link_client is not None)
    config.setup_logging(args.verbose, config.LOG_FILE if tray else config.CLI_LOG_FILE)
    cfg = config.load()  # after logging, so a bad config.json is reported in the log
    log = logging.getLogger("gchat_notifier")
    osutil.set_dpi_aware()

    if args.open is not None:
        launcher.open_url(cfg, launcher.parse_launch_uri(args.open))
        return 0

    if args.link_client is not None:  # "" too: it fails below instead of starting the tray. The scripted twin of Settings → Choose client file…
        from .client_file import link_client_file
        try:
            removed = link_client_file(args.link_client)
        except (OSError, ValueError) as exc:  # logged too: the packaged exe has no console
            log.warning("client file not linked: %s", exc)
            print(f"Not linked: {exc}", file=sys.stderr)
            return 1
        print("Client file linked" + (" (the previous sign-in was removed)" if removed else "")
              + ". Next: sign in (Settings -> Sign in with Google, or --signin).")
        return 0

    if args.settings or args.about:
        from .settings import run
        return run(cfg, about=args.about)

    if args.parked:
        from .parked_window import run
        return run(cfg)

    if args.setup:
        install = _install_module()
        for line in install.setup(startup=not args.no_startup):
            print(line)
        return 0

    if args.uninstall:
        install = _install_module()
        return install.run_uninstall(quiet=args.quiet or args.purge, purge=args.purge)

    if args.demo and osutil.MAC:
        from .popup_mac import demo
        print(demo())
        return 0

    if args.demo and cfg["popup_position"] == "top-right":
        from .popup import demo
        print(demo())
        return 0

    if args.demo:
        from .toast import Toaster
        Toaster(config.AUMID).show(
            "Demo sender in Demo space",
            f"This is a test alert from {config.DISPLAY_NAME}. Click it to open Google Chat.",
            launcher.build_launch_uri(launcher.CHAT_HOME), group="demo", tag="demo",
            sound=bool(cfg["sound"]),
        )
        return 0

    if args.signin:
        from . import auth
        try:
            auth.sign_in(cfg)
        except auth.SignInError as exc:
            print(f"Sign-in failed: {exc}", file=sys.stderr)
            return 1
        print("Signed in.")
        return 0

    if args.wait_for:  # restarting to apply settings: let the old copy finish first
        osutil.wait_for_exit(args.wait_for)
    instance = osutil.acquire_single_instance()  # held until the process exits
    if instance is None:
        log.info("already running")
        return 0
    if osutil.MAC:
        from . import install_mac
        if install_mac.first_start():  # start at login, the Chrome Chat app: what an installer would do
            cfg = config.load()  # with the Chat app it found
    osutil.prepare_tray(lambda uri: launcher.open_url(cfg, launcher.parse_launch_uri(uri)))
    from .app import App
    log.info("starting")
    App(cfg).run()
    log.info("stopped")
    return 0


def _install_module():
    """install (Windows: registry, shortcuts) or install_mac (login item, Chat app)."""
    if osutil.MAC:
        from . import install_mac
        return install_mac
    from . import install
    return install


if __name__ == "__main__":
    sys.exit(main())
