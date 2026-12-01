import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from gchat_notifier import launcher
from gchat_notifier.toast import toast_xml


class LauncherTests(unittest.TestCase):
    def test_round_trip(self):
        url = "https://chat.google.com/room/AAA?cls=7"
        self.assertEqual(launcher.parse_launch_uri(launcher.build_launch_uri(url)), url)

    def test_windows_style_slashes_accepted(self):
        uri = "gchat-notifier://open/?u=https%3A%2F%2Fchat.google.com%2Fdm%2FX"
        self.assertEqual(launcher.parse_launch_uri(uri), "https://chat.google.com/dm/X")

    def test_rejects_other_hosts_and_tricks(self):
        for bad in [
            "https://evil.example/",
            "http://chat.google.com/",
            "https://chat.google.com.evil.example/",
            "https://user@chat.google.com/",
            "https://chat.google.com:8443/",
            "https://:@chat.google.com/",
            "file:///C:/Windows/system32/calc.exe",
            "javascript:alert(1)",
        ]:
            with self.subTest(bad=bad):
                self.assertIsNone(launcher.parse_launch_uri(launcher.build_launch_uri(bad)))
        self.assertIsNone(launcher.parse_launch_uri("gchat-notifier:run?u=https%3A%2F%2Fchat.google.com%2F"))
        self.assertIsNone(launcher.parse_launch_uri("other:open?u=https%3A%2F%2Fchat.google.com%2F"))

    def test_open_url_uses_chrome_app_with_single_url_argument(self):
        cfg = {"chat_pwa": {"chrome": __file__, "profile": "Default", "app_id": "a" * 32}}
        with mock.patch.object(launcher.subprocess, "Popen") as popen:
            launcher.open_url(cfg, "https://chat.google.com/room/A")
        args = popen.call_args.args[0]
        self.assertEqual(args[1:], ["--profile-directory=Default", "--app-id=" + "a" * 32,
                                    "--app-launch-url-for-shortcuts-menu-item=https://chat.google.com/room/A"])

    def test_gmail_link_round_trips_and_opens_in_work_profile(self):
        url = "https://mail.google.com/mail/?authuser=alex%40example.com#all/t1"
        self.assertEqual(launcher.parse_launch_uri(launcher.build_launch_uri(url)), url)
        cfg = {"chat_pwa": {"chrome": __file__, "profile": "Default", "app_id": "a" * 32}}
        with mock.patch.object(launcher.subprocess, "Popen") as popen:
            launcher.open_url(cfg, url)
        self.assertEqual(popen.call_args.args[0], [__file__, "--profile-directory=Default", url])
        self.assertIsNone(launcher.parse_launch_uri(launcher.build_launch_uri("https://mail.google.com.evil.example/")))

    def test_meet_and_calendar_links_open_in_work_profile(self):
        cfg = {"chat_pwa": {"chrome": __file__, "profile": "Default", "app_id": "a" * 32}}
        for url in ("https://meet.google.com/abc-defg-hij",
                    "https://calendar.google.com/calendar/event?eid=xyz"):
            with self.subTest(url=url):
                self.assertEqual(launcher.parse_launch_uri(launcher.build_launch_uri(url)), url)
                with mock.patch.object(launcher.subprocess, "Popen") as popen:
                    launcher.open_url(cfg, url)
                self.assertEqual(popen.call_args.args[0], [__file__, "--profile-directory=Default", url])
        self.assertIsNone(launcher.parse_launch_uri(launcher.build_launch_uri("https://zoom.us/j/1")))

    def test_dot_profiles_rejected(self):
        for profile in (".", "..", " .. "):
            with self.subTest(profile=profile):
                self.assertIsNone(launcher.chrome_target({"chat_pwa": {"chrome": __file__, "profile": profile}}))

    def test_bad_app_id_falls_back_to_default_browser(self):
        cfg = {"chat_pwa": {"chrome": __file__, "profile": "Default", "app_id": "--evil"}}
        with mock.patch.object(launcher.subprocess, "Popen") as popen, \
             mock.patch.object(launcher.osutil, "open_in_browser") as browser:
            launcher.open_url(cfg, "https://evil.example/")
        popen.assert_not_called()
        browser.assert_called_once_with(launcher.CHAT_HOME)


class ToastXmlTests(unittest.TestCase):
    def test_escapes_text_and_strips_control_chars(self):
        launch = "gchat-notifier:open?u=a\"b'c"
        xml = toast_xml('A <b>&"', "x\x07y </text><text>z", launch, True)
        root = ET.fromstring(xml)  # must stay well-formed whatever the message says
        texts = [t.text for t in root.iter("text")]
        self.assertEqual(texts, ['A <b>&"', "xy </text><text>z"])
        self.assertEqual(root.get("launch"), launch)
        self.assertEqual(root.find("actions/action").get("arguments"), launch)
        self.assertNotIn("\x07", xml)


if __name__ == "__main__":
    unittest.main()
