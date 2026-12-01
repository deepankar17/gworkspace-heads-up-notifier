"""The macOS pieces. The pure helpers run on every system; the ones that need macOS itself
(AppKit, the Keychain, file locks) run only there, in the macOS CI job."""

import base64
import os
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from gchat_notifier import install_mac, keychain, macutil, popup_mac
from gchat_notifier.config import MAC, MAC_CHROME as CHROME


class FrontWindowTests(unittest.TestCase):
    windows = [
        {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 25, "kCGWindowName": "menu extra"},
        {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 0, "kCGWindowName": "Inbox - alex@example.com - Example Mail"},
        {"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowName": "Other"},
    ]

    def test_front_window_title_when_macos_shares_it(self):
        self.assertEqual(macutil.front_title(self.windows, 7, "Google Chrome"),
                         "Inbox - alex@example.com - Example Mail")

    def test_app_name_without_screen_recording_permission(self):
        unnamed = [{"kCGWindowOwnerPID": 5, "kCGWindowLayer": 0}]
        self.assertEqual(macutil.front_title(unnamed, 5, "Google Chat"), "Google Chat")
        self.assertEqual(macutil.front_title([], 5, "Google Chat"), "Google Chat")

    def test_chat_app_name_matches_the_chat_window_pattern(self):
        import re

        from gchat_notifier.config import DEFAULTS
        self.assertTrue(re.search(DEFAULTS["chat_window_title_regex"], "Google Chat"))
        self.assertFalse(re.search(DEFAULTS["chat_window_title_regex"], "Google Chrome"))

    def test_full_screen_is_a_window_filling_a_display(self):
        displays = [(0, 0, 1512, 982), (1512, 0, 1920, 1080)]
        full = [{"kCGWindowOwnerPID": 3, "kCGWindowBounds": {"X": 1512, "Y": 0, "Width": 1920, "Height": 1080}}]
        zoomed = [{"kCGWindowOwnerPID": 1, "kCGWindowLayer": 24,  # the menu bar above it
                   "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1512, "Height": 33}},
                  {"kCGWindowOwnerPID": 3, "kCGWindowBounds": {"X": 0, "Y": 33, "Width": 1512, "Height": 949}}]
        self.assertTrue(macutil.covers_a_display(full, 3, displays))
        self.assertFalse(macutil.covers_a_display(zoomed, 3, displays))  # the menu bar still shows
        self.assertFalse(macutil.covers_a_display(full, 4, displays))  # another app's window

    def test_full_screen_below_a_notch(self):
        display = [(0, 0, 1512, 982)]
        below_notch = [{"kCGWindowOwnerPID": 3, "kCGWindowLayer": 0,
                        "kCGWindowBounds": {"X": 0, "Y": 33, "Width": 1512, "Height": 949}}]
        menu_bar = [{"kCGWindowOwnerPID": 1, "kCGWindowLayer": 24,
                     "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1512, "Height": 33}}]
        self.assertTrue(macutil.covers_a_display(below_notch, 3, display))  # the menu bar is hidden
        self.assertFalse(macutil.covers_a_display(menu_bar + below_notch, 3, display))  # zoomed window
        half = [{"kCGWindowOwnerPID": 3, "kCGWindowBounds": {"X": 0, "Y": 33, "Width": 756, "Height": 949}}]
        self.assertFalse(macutil.covers_a_display(half, 3, display))  # split view half

    def test_work_area_measured_from_the_top(self):
        # 982 pt high screen, menu bar 33 pt, Dock 70 pt at the bottom
        self.assertEqual(macutil.flip_work_area(982, (0, 70, 1512, 879)), (0, 33, 1512, 912))


class PathTests(unittest.TestCase):
    def test_bundle_of_the_packaged_executable(self):
        exe = "/Applications/GWorkspace Heads-Up Notifier.app/Contents/MacOS/GWorkspaceHeadsUpNotifier"
        self.assertEqual(macutil.bundle_of(exe), Path("/Applications/GWorkspace Heads-Up Notifier.app"))
        self.assertIsNone(macutil.bundle_of("/usr/local/bin/python3"))

    def test_lock_file_named_after_the_mutex(self):
        self.assertEqual(macutil.lock_path("Local\\gchat-notifier-tray").name, "gchat-notifier-tray.lock")
        self.assertEqual(macutil.lock_path("../../x").name, ".._.._x.lock")  # never leaves the folder
        self.assertEqual(macutil.lock_path("../../x").parent, macutil.APP_DIR)


class InstallMacTests(unittest.TestCase):
    def test_login_item_runs_the_app_in_the_desktop_session(self):
        plist = install_mac.agent_plist(["/Applications/X.app/Contents/MacOS/X"])
        self.assertEqual(plist["ProgramArguments"], ["/Applications/X.app/Contents/MacOS/X"])
        self.assertEqual((plist["Label"], plist["RunAtLoad"], plist["LimitLoadToSessionType"]),
                         ("GWorkspace.HeadsUpNotifier", True, "Aqua"))
        self.assertNotIn("KeepAlive", plist)  # Quit means quit

    def test_no_login_item_for_the_disk_image_or_a_translocated_copy(self):
        for program in ("/Volumes/GWorkspace Heads-Up Notifier/X.app/Contents/MacOS/X",
                        "/private/var/folders/ab/T/AppTranslocation/1234/d/X.app/Contents/MacOS/X"):
            with self.subTest(program=program):
                self.assertTrue(install_mac.temporary_location([program]))
        self.assertFalse(install_mac.temporary_location(["/Applications/X.app/Contents/MacOS/X"]))
        with tempfile.TemporaryDirectory() as tmp:
            agent, mark = Path(tmp) / "agent.plist", Path(tmp) / "mark.done"
            with mock.patch.object(install_mac, "AGENT", agent), mock.patch.object(install_mac, "SETUP_MARK", mark), \
                    mock.patch.object(install_mac.macutil, "self_command",
                                      return_value=["/Volumes/D/X.app/Contents/MacOS/X"]):
                self.assertFalse(install_mac.first_start())
            self.assertFalse(agent.exists())
            self.assertFalse(mark.exists())  # set up on the first start from Applications

    def test_uninstall_lets_a_reinstall_set_up_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent, mark = Path(tmp) / "agent.plist", Path(tmp) / "mark.done"
            agent.write_bytes(b"x")
            mark.write_bytes(b"")
            with mock.patch.object(install_mac, "AGENT", agent), mock.patch.object(install_mac, "SETUP_MARK", mark), \
                    mock.patch.object(install_mac.subprocess, "run"), \
                    mock.patch.object(install_mac.os, "getuid", create=True, return_value=501), \
                    mock.patch.object(install_mac.macutil, "lock_holder", return_value=None):
                install_mac.uninstall(purge=False)
            self.assertFalse(agent.exists())
            self.assertFalse(mark.exists())

    def test_chat_app_from_chromes_info_plist(self):
        info = {"CrAppModeShortcutID": "mdpkiolbdkhdjpekfbkbmhigcaggjagi",
                "CrAppModeProfileDir": "/Users/alex/Library/Application Support/Google/Chrome/Profile 2"}
        self.assertEqual(install_mac.parse_chat_app(info, CHROME),
                         {"chrome": CHROME, "profile": "Profile 2", "app_id": "mdpkiolbdkhdjpekfbkbmhigcaggjagi"})
        self.assertEqual(install_mac.parse_chat_app({"CrAppModeShortcutID": "--evil"}, CHROME)["app_id"], "")
        self.assertEqual(install_mac.parse_chat_app({}, CHROME)["profile"], "Default")
        self.assertIsNone(install_mac.parse_chat_app({"CrAppModeProfileDir": ".."}, CHROME))

    def test_finds_the_chat_app_in_chrome_apps(self):
        import plistlib
        with tempfile.TemporaryDirectory() as tmp:
            contents = Path(tmp) / "Chrome Apps.localized" / "Google Chat.app" / "Contents"
            contents.mkdir(parents=True)
            (contents / "Info.plist").write_bytes(plistlib.dumps(
                {"CrAppModeShortcutID": "a" * 32, "CrAppModeProfileDir": "Default"}))
            with mock.patch.object(install_mac, "SHIM_FOLDERS", (Path(tmp) / "Chrome Apps.localized",)):
                self.assertEqual(install_mac.find_chat_app(CHROME)["app_id"], "a" * 32)

    def test_setup_once_then_follows_a_moved_app(self):
        import plistlib
        with tempfile.TemporaryDirectory() as tmp:
            agent, mark = Path(tmp) / "agent.plist", Path(tmp) / "mark.done"
            with mock.patch.object(install_mac, "AGENT", agent), mock.patch.object(install_mac, "SETUP_MARK", mark), \
                    mock.patch.object(install_mac, "APP_DIR", Path(tmp)), \
                    mock.patch.object(install_mac, "find_chrome", return_value=None), \
                    mock.patch("gchat_notifier.icons.fetch_google_icons", return_value=False) as fetch, \
                    mock.patch.object(install_mac.macutil, "self_command", return_value=["/A/X.app/Contents/MacOS/X"]):
                install_mac.first_start()
                self.assertTrue(mark.exists())
                fetch.assert_called_once()  # Google's banner icons, as the Windows installer does
                self.assertEqual(plistlib.loads(agent.read_bytes())["ProgramArguments"], ["/A/X.app/Contents/MacOS/X"])
                with mock.patch.object(install_mac.macutil, "self_command", return_value=["/B/X.app/Contents/MacOS/X"]):
                    install_mac.first_start()
                self.assertEqual(plistlib.loads(agent.read_bytes())["ProgramArguments"], ["/B/X.app/Contents/MacOS/X"])
                agent.unlink()  # turned off: a later start leaves it off
                install_mac.first_start()
                self.assertFalse(agent.exists())


class FakeSecurity:
    """Stands in for /usr/bin/security: one Keychain item."""

    def __init__(self, keep=True):
        self.item, self.keep, self.argv = None, keep, []

    def __call__(self, argv, input="", **_kw):
        self.argv.append(argv)
        command = argv[1:] if argv[1] != "-i" else input.split()
        if command[0] == "add-generic-password" and self.keep:
            self.item = command[command.index("-w") + 1]
        if command[0] == "find-generic-password":
            if self.item is None:
                return subprocess.CompletedProcess(argv, 44, "", "")
            return subprocess.CompletedProcess(argv, 0, self.item + "\n", "")
        if command[0] == "delete-generic-password":
            found, self.item = self.item is not None, None
            return subprocess.CompletedProcess(argv, 0 if found else 44, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


class KeychainTests(unittest.TestCase):
    def test_round_trip_keeps_the_token_out_of_arguments(self):
        token = b'{"refresh_token": "1//secret", "scopes": ["a", "b"]}'
        fake = FakeSecurity()
        with mock.patch.object(keychain.subprocess, "run", fake):
            marker = keychain.protect(token)
            self.assertEqual(zlib.decompress(base64.b64decode(fake.item)), token)  # compressed, base64
            self.assertTrue(marker.startswith(keychain.MARKER))
            self.assertNotEqual(marker, keychain.protect(token))  # token.bin changes on every sign-in
            self.assertEqual(keychain.unprotect(marker), token)
            keychain.forget()
            keychain.forget()  # already gone: fine
            with self.assertRaises(OSError):
                keychain.unprotect(marker)
        self.assertFalse(any("secret" in " ".join(a) for a in fake.argv))
        self.assertTrue(all(fake.item is None or fake.item not in " ".join(a) for a in fake.argv))

    def test_a_refused_store_is_an_error(self):
        with mock.patch.object(keychain.subprocess, "run", FakeSecurity(keep=False)), self.assertRaises(OSError):
            keychain.protect(b"x")

    def test_windows_token_file_is_not_a_marker(self):
        with self.assertRaises(ValueError):
            keychain.unprotect(b"\x01\x00\x00\x00 DPAPI blob")

    @unittest.skipUnless(MAC and os.environ.get("GCN_KEYCHAIN_TEST") == "1",
                         "writes the real login Keychain; set GCN_KEYCHAIN_TEST=1 on a Mac")
    def test_real_keychain_round_trip(self):
        # A token as large as Google allows (2048-byte access token) still fits one security command.
        token = ('{"token": "ya29.' + "A" * 2048 + '", "refresh_token": "1//' + "r" * 100 + '"}').encode()
        with mock.patch.object(keychain, "SERVICE", "gchat-notifier-test"):
            try:
                marker = keychain.protect(token)
                self.assertEqual(keychain.unprotect(marker), token)
            finally:
                keychain.forget()
            with self.assertRaises(OSError):
                keychain.unprotect(marker)


class BannerLayoutTests(unittest.TestCase):
    def test_parts_stack_down_and_fit_the_banner(self):
        short, tall = popup_mac.card_layout(15), popup_mac.card_layout(200)
        self.assertGreaterEqual(short["height"], popup_mac.BASE_H)  # never smaller than the Windows banner
        self.assertGreater(tall["height"], short["height"])  # grows with the text, up to 3 lines
        self.assertLess(short["title"][1], short["body"][1])
        self.assertLess(short["body"][1], short["foot"][1])
        self.assertLessEqual(tall["body"][3], popup_mac.BODY_LINE_H * popup_mac.BODY_MAX_LINES + 2)
        for parts in (short, tall):
            x, y, w, h = parts["foot"]
            self.assertLessEqual(y + h + popup_mac.PAD_Y, parts["height"])
            self.assertLessEqual(x + w, popup_mac.BASE_W)
            cx, _, cw, _ = parts["close"]
            self.assertLessEqual(cx + cw, popup_mac.BASE_W)
            self.assertLess(parts["time"][0] + parts["time"][2], cx + 4)  # the time stays left of the ✕

    def test_first_matching_target_wins(self):
        targets = [((0, 0, 10, 10), "close"), ((0, 0, 100, 100), "foot")]
        self.assertEqual(popup_mac.hit(targets, 5, 5), "close")
        self.assertEqual(popup_mac.hit(targets, 50, 50), "foot")
        self.assertIsNone(popup_mac.hit(targets, 150, 5))

    def test_appkit_origin_counts_from_the_bottom(self):
        self.assertEqual(popup_mac.to_appkit_origin(1100, 47, 84, 982), (1100, 851))


@unittest.skipUnless(MAC, "macOS only")
class LiveMacTests(unittest.TestCase):
    def test_single_instance_lock(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(macutil, "APP_DIR", Path(tmp)):
            first = macutil.acquire_single_instance("Local\\test-instance")
            self.assertIsNotNone(first)
            self.assertIsNone(macutil.acquire_single_instance("Local\\test-instance"))
            self.assertEqual(macutil.lock_path("Local\\test-instance").read_text(), str(os.getpid()))
            self.assertIsNone(macutil.lock_holder("Local\\test-instance"))  # held by this very process
            first.close()
            self.assertIsNone(macutil.lock_holder("Local\\test-instance"))  # an old file: nobody holds it
            again = macutil.acquire_single_instance("Local\\test-instance")
            self.assertIsNotNone(again)
            again.close()

    def test_lock_holder_names_the_other_running_copy(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(macutil, "APP_DIR", Path(tmp)):
            holder = subprocess.Popen(
                [sys.executable, "-c", "import sys, time; from pathlib import Path; from unittest import mock; "
                 "from gchat_notifier import macutil; "
                 "mock.patch.object(macutil, 'APP_DIR', Path(sys.argv[1])).start(); "
                 "h = macutil.acquire_single_instance('Local\\\\test-holder'); print('ready', flush=True); "
                 "time.sleep(30)", tmp], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(holder.stdout.readline().strip(), "ready")
                self.assertEqual(macutil.lock_holder("Local\\test-holder"), holder.pid)
            finally:
                holder.kill()
                holder.wait()
            self.assertIsNone(macutil.lock_holder("Local\\test-holder"))  # its lock went with it

    def test_the_menu_bar_is_seen_on_a_normal_desktop(self):
        # quiet_now() tells a zoomed window from full screen below a notch by the menu bar
        # (a window at kCGMainMenuWindowLevel at the top of the display): it must be there.
        import Quartz
        frame = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        bars = [w for w in macutil._on_screen_windows() if w.get("kCGWindowLayer") == macutil.MENU_BAR_LAYER
                and abs(macutil._bounds(w)[1] - frame.origin.y) <= 1]
        self.assertTrue(bars, "no menu bar window found; full-screen detection would misjudge zoomed windows")

    def test_screen_and_front_app_queries_answer(self):
        left, top, right, bottom = macutil.work_area()
        self.assertGreater(right - left, 300)
        self.assertGreater(bottom - top, 300)
        self.assertIsInstance(macutil.quiet_now(), bool)
        self.assertIsInstance(macutil.foreground_title(), str)
        self.assertIsInstance(macutil.dark_mode(), bool)

    def test_wait_for_exit_returns_once_the_process_is_gone(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()  # reaped: its pid is free
        macutil.wait_for_exit(child.pid, timeout_s=5)


if __name__ == "__main__":
    unittest.main()
