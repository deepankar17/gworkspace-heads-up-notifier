import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gchat_notifier import client_file, config, settings
from gchat_notifier.config import DEFAULTS

GOOD = {"installed": {"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "s",
                      "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                      "token_uri": "https://oauth2.googleapis.com/token",
                      "redirect_uris": ["http://localhost"]}}


def cfg():
    return config._validate(json.loads(json.dumps(DEFAULTS)))


class ClientFileTests(unittest.TestCase):
    def test_desktop_client_accepted(self):
        self.assertIsNone(settings.check_client_file(json.dumps(GOOD).encode()))
        self.assertIsNone(settings.check_client_file(b"\xef\xbb\xbf" + json.dumps(GOOD).encode()))  # BOM

    def test_wrong_files_are_explained(self):
        web = {"web": GOOD["installed"]}
        no_secret = {"installed": {**GOOD["installed"], "client_secret": ""}}
        odd_id = {"installed": {**GOOD["installed"], "client_id": "abc"}}
        elsewhere = {"installed": {**GOOD["installed"], "token_uri": "https://evil.example/token"}}
        for data, word in ((b"not json", "JSON"), (b"[1]", "not an OAuth"), (json.dumps(web).encode(), "Web"),
                           (json.dumps(no_secret).encode(), "Desktop app"), (json.dumps(odd_id).encode(), "client id"),
                           (json.dumps(elsewhere).encode(), "not Google")):
            with self.subTest(word=word):
                self.assertIn(word, settings.check_client_file(data))

    def test_link_copies_a_good_file_and_refuses_a_bad_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, target = Path(tmp) / "download.json", Path(tmp) / "app" / "client_secret.json"
            src.write_text(json.dumps(GOOD), encoding="utf-8")
            settings.link_client_file(src, target)
            self.assertEqual(settings.linked_client_id(target), GOOD["installed"]["client_id"])
            src.write_text('{"web": {}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                settings.link_client_file(src, target)
            self.assertEqual(settings.linked_client_id(target), GOOD["installed"]["client_id"])  # kept

    def test_a_different_client_removes_the_old_sign_in(self):
        other = {"installed": {**GOOD["installed"], "client_id": "456-def.apps.googleusercontent.com"}}
        with tempfile.TemporaryDirectory() as tmp:
            src, target, token = Path(tmp) / "download.json", Path(tmp) / "client_secret.json", Path(tmp) / "token.bin"
            src.write_text(json.dumps(GOOD), encoding="utf-8")
            settings.link_client_file(src, target)
            token.write_bytes(b"signed in")
            self.assertFalse(settings.link_client_file(src, target))  # same client again: sign-in kept
            self.assertTrue(token.exists())
            src.write_text('{"web": {}}', encoding="utf-8")
            with self.assertRaises(ValueError):  # refused file: nothing changes
                settings.link_client_file(src, target)
            self.assertTrue(token.exists())
            src.write_text(json.dumps(other), encoding="utf-8")
            self.assertTrue(settings.link_client_file(src, target))  # new project: its token is useless now
            self.assertFalse(token.exists())

    def test_a_stuck_token_does_not_fail_the_link(self):
        other = {"installed": {**GOOD["installed"], "client_id": "456-def.apps.googleusercontent.com"}}
        with tempfile.TemporaryDirectory() as tmp:
            src, target = Path(tmp) / "download.json", Path(tmp) / "client_secret.json"
            src.write_text(json.dumps(GOOD), encoding="utf-8")
            settings.link_client_file(src, target)
            (Path(tmp) / "token.bin").write_bytes(b"signed in")
            src.write_text(json.dumps(other), encoding="utf-8")
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("in use")), \
                    self.assertLogs(client_file.log, "WARNING"):
                self.assertFalse(settings.link_client_file(src, target))  # linked, with a warning
            self.assertEqual(settings.linked_client_id(target), other["installed"]["client_id"])


class LinkClientCommandTests(unittest.TestCase):
    def test_link_client_command_checks_and_copies(self):
        from gchat_notifier import __main__ as cli

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli.config, "setup_logging"), \
                mock.patch.object(client_file, "CLIENT_SECRET_FILE", Path(tmp) / "app" / "client_secret.json"), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            good, bad = Path(tmp) / "good.json", Path(tmp) / "bad.json"
            good.write_text(json.dumps(GOOD), encoding="utf-8")
            bad.write_text('{"web": {}}', encoding="utf-8")
            self.assertEqual(cli.main(["--link-client", str(bad)]), 1)
            self.assertIsNone(settings.linked_client_id())
            self.assertEqual(cli.main(["--link-client", str(good)]), 0)
            self.assertEqual(settings.linked_client_id(), GOOD["installed"]["client_id"])

    def test_no_console_output_survives_non_ascii(self):
        from gchat_notifier import __main__ as cli

        with mock.patch.object(cli.config, "setup_logging"), mock.patch("sys.stdout", None), \
                mock.patch("sys.stderr", None), mock.patch.object(cli.config, "load", return_value={}), \
                mock.patch("gchat_notifier.client_file.link_client_file"):
            self.assertEqual(cli.main(["--link-client", "x.json"]), 0)  # packaged app: no console
            self.addCleanup(sys.stdout.close)  # the stand-in main() opened
            print("arrow → and ✓")  # the stand-in stream must take any character

    def test_empty_path_fails_instead_of_starting_the_tray(self):
        from gchat_notifier import __main__ as cli

        with mock.patch.object(cli.config, "setup_logging"), mock.patch("sys.stdout"), mock.patch("sys.stderr"), \
                mock.patch("gchat_notifier.app.App") as app:
            self.assertEqual(cli.main(["--link-client", ""]), 1)
        app.assert_not_called()

    def test_about_opens_settings_at_its_about_tab_not_the_tray(self):
        from gchat_notifier import __main__ as cli

        with mock.patch.object(cli.config, "setup_logging") as logging_to, mock.patch("sys.stdout"), \
                mock.patch("sys.stderr"), mock.patch.object(cli.config, "load", return_value={}), \
                mock.patch.object(settings, "run", return_value=0) as run, mock.patch("gchat_notifier.app.App") as app:
            self.assertEqual(cli.main(["--about"]), 0)
            self.assertEqual(cli.main(["--settings"]), 0)
        self.assertEqual(run.call_args_list, [mock.call({}, about=True), mock.call({}, about=False)])
        app.assert_not_called()
        self.assertEqual(logging_to.call_args.args[1], cli.config.CLI_LOG_FILE)  # the tray's log is the tray's

    def test_about_while_settings_is_open_asks_that_window_for_about(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "APP_DIR", Path(tmp)), \
                mock.patch.object(config, "SHOW_ABOUT_FILE", Path(tmp) / "show-about"), \
                mock.patch.object(settings.osutil, "acquire_single_instance", return_value=None), \
                mock.patch.object(settings.osutil, "focus_existing") as focus:
            self.assertEqual(settings.run({}), 0)  # Settings… : comes forward as it is
            self.assertFalse(config.SHOW_ABOUT_FILE.exists())
            self.assertEqual(settings.run({}, about=True), 0)  # About…
            self.assertTrue(config.SHOW_ABOUT_FILE.exists())
        self.assertEqual(focus.call_count, 2)


class FormTests(unittest.TestCase):
    def test_round_trip_keeps_the_config(self):
        base = cfg()
        self.assertEqual(settings.apply_form(base, settings.form_values(base)), base)

    def test_choices_map_to_config(self):
        form = settings.form_values(cfg())
        form.update({"alert_on": "mentions", "mentions_include_direct_messages": False, "mentions_include_all": False,
                     "stay.mail": False, "secs.mail": "20", "text.calendar": False, "present.calendar": True,
                     "minutes": "1; 10, 10", "popup_position": "windows", "email_alerts": False, "poll": "30",
                     "nudge": "0"})
        new = settings.apply_form(cfg(), form)
        self.assertEqual((new["alert_on"], new["mentions_include_direct_messages"], new["mentions_include_all"]),
                         ("mentions", False, False))
        self.assertEqual(new["banner_seconds"], {"chat_dm": 0, "chat": 0, "mail": 20, "calendar": 0})
        self.assertEqual((new["show_text"]["calendar"], new["show_text"]["mail"]), (False, True))
        self.assertEqual(new["show_while_presenting"], {"chat_dm": False, "chat": False, "mail": False, "calendar": True})
        self.assertEqual(new["calendar_reminder_minutes"], [10, 1])
        self.assertEqual((new["popup_position"], new["email_alerts"], new["poll_seconds"]), ("windows", False, 30))
        self.assertEqual(new["nudge_minutes"], 0)  # never
        form.update({"stay.mail": True, "secs.mail": "oops"})  # ignored while the banner stays
        self.assertEqual(settings.apply_form(cfg(), form)["banner_seconds"]["mail"], 0)

    def test_bad_numbers_are_refused_with_a_message(self):
        for key, value, word in (("minutes", "", "at least one"), ("minutes", "10, x", "whole number"),
                                 ("minutes", "2000", "between"), ("poll", "2", "between"),
                                 ("secs.chat", "0", "between"), ("nudge", "-1", "between"),
                                 ("nudge", "121", "between"), ("nudge", "soon", "whole number")):
            form = settings.form_values(cfg())
            form.update({key: value, "stay.chat": False})
            with self.subTest(key=key, value=value), self.assertRaises(ValueError) as caught:
                settings.apply_form(cfg(), form)
            self.assertIn(word, str(caught.exception))

    def test_saved_file_loads_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            new = dict(cfg(), alert_on="all")
            with mock.patch.object(config, "CONFIG_FILE", path), mock.patch.object(config, "APP_DIR", Path(tmp)):
                settings.save_config(new)
                self.assertEqual(config.load()["alert_on"], "all")
                path.write_text('{"alert_on": ', encoding="utf-8")  # half written
                with self.assertRaises(ValueError):
                    config.read_user(strict=True)
                self.assertEqual(config.read_user(), {})
                path.write_text("[]", encoding="utf-8")  # valid JSON, but not settings
                self.assertEqual(config.load()["alert_on"], config.DEFAULTS["alert_on"])


class AboutTests(unittest.TestCase):
    def test_what_the_about_tab_offers_after_a_check(self):
        newer = settings.update.Release("99.0.0", settings.update.release_page("99.0.0"))
        same = settings.update.Release(settings.__version__, "page")
        self.assertEqual(settings.update_offer(None, "GitHub returned 503", False),
                         ("Could not check for updates: GitHub returned 503.", "Try again", "check"))
        self.assertEqual(settings.update_offer(same, None, True)[1:], ("Check again", "check"))
        text, button, action = settings.update_offer(newer, None, True)
        self.assertEqual((button, action), ("Update to version 99.0.0", "install"))
        self.assertIn("settings and sign-in stay", text)
        self.assertEqual(settings.update_offer(newer, None, False),  # Mac, portable or source copy
                         ("Version 99.0.0 is available.", "Download version 99.0.0", "download"))


@unittest.skipUnless(os.environ.get("GCHAT_UI_TESTS") == "1", "opens a real window; set GCHAT_UI_TESTS=1")
class SettingsWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()  # the window takes About… requests: never the real app's
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "SHOW_ABOUT_FILE", Path(tmp.name) / "show-about")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_about_tab_shows_the_version_checks_and_updates_in_one_click(self):
        import time
        import tkinter as tk

        newer = settings.update.Release("99.0.0", settings.update.release_page("99.0.0"), "url", "sha")

        def wait_for(condition):
            deadline = time.monotonic() + 5
            while not condition() and time.monotonic() < deadline:
                root.update()
                time.sleep(0.02)
            self.assertTrue(condition())

        with mock.patch("gchat_notifier.auth.load_credentials", return_value=None), \
             mock.patch.object(settings.update, "latest", return_value=newer) as latest, \
             mock.patch.object(settings.update, "can_install", return_value=True), \
             mock.patch.object(settings.update, "install_release",
                               side_effect=settings.update.UpdateError("The download stopped (Timeout)")) as install:
            root = tk.Tk()
            try:
                window = settings.SettingsWindow(root, cfg(), about=True)
                root.update()
                tabs = window.tabs
                self.assertEqual(tabs.select(), str(window.about_tab))  # opened at About
                texts = [w.cget("text") for w in window.about_tab.winfo_children() if isinstance(w, tk.ttk.Label)]
                self.assertIn(f"Version {settings.__version__}", texts)
                wait_for(lambda: window.update_button.cget("text") == "Update to version 99.0.0")  # checked by itself
                latest.assert_called_once_with()
                self.assertEqual(window.news_link.cget("text"), "What's new in version 99.0.0")
                with self.assertLogs(settings.log, "WARNING"):
                    window.update_button.invoke()
                    wait_for(lambda: window.update_button.cget("text") == "Try again")
                install.assert_called_once_with(newer)
                self.assertEqual(window.update_label.cget("text"), "The download stopped (Timeout).")
                tabs.select(0)
                root.update()
                tabs.select(window.about_tab)  # shown again: no second check of its own
                root.update()
                latest.assert_called_once_with()
            finally:
                root.destroy()

    def test_about_tab_waits_for_a_click_when_daily_checks_are_off(self):
        import time
        import tkinter as tk

        quiet = {**cfg(), "check_for_updates": False}
        with mock.patch("gchat_notifier.auth.load_credentials", return_value=None), \
             mock.patch.object(settings.update, "latest") as latest:
            root = tk.Tk()
            try:
                window = settings.SettingsWindow(root, quiet, about=True)
                root.update()
                latest.assert_not_called()  # nothing is sent to GitHub until you ask
                self.assertEqual(window.update_button.cget("text"), "Check for updates")
                latest.side_effect = ValueError("odd answer")  # something unforeseen
                with self.assertLogs(settings.log, "ERROR"):
                    window.update_button.invoke()
                    deadline = time.monotonic() + 5
                    while window.update_button.cget("text") != "Try again" and time.monotonic() < deadline:
                        root.update()
                        time.sleep(0.02)
                self.assertEqual(window.update_label.cget("text"),  # not stuck on "Asking GitHub…"
                                 "Could not check for updates: something went wrong (ValueError).")
            finally:
                root.destroy()

    def test_open_window_switches_to_about_when_the_tray_asks(self):
        import time
        import tkinter as tk

        quiet = {**cfg(), "check_for_updates": False}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "SHOW_ABOUT_FILE", Path(tmp) / "show-about"), \
                mock.patch("gchat_notifier.auth.load_credentials", return_value=None):
            root = tk.Tk()
            try:
                window = settings.SettingsWindow(root, quiet)
                root.update()
                self.assertEqual(window.tabs.index("current"), 0)
                config.SHOW_ABOUT_FILE.touch()  # the tray's About…, from another process
                deadline = time.monotonic() + 5
                while window.tabs.select() != str(window.about_tab) and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.02)
                self.assertEqual(window.tabs.select(), str(window.about_tab))
                self.assertFalse(config.SHOW_ABOUT_FILE.exists())  # taken: it does not switch again
            finally:
                root.destroy()

    def test_options_follow_choices_and_save_writes_the_file(self):
        import tkinter as tk

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "CONFIG_FILE", Path(tmp) / "config.json"), \
                mock.patch.object(client_file, "CLIENT_SECRET_FILE", Path(tmp) / "client_secret.json"), \
                mock.patch("gchat_notifier.auth.load_credentials", return_value=None):
            root = tk.Tk()
            try:
                window = settings.SettingsWindow(root, cfg())
                window.refresh_account()  # normally right after the first paint
                self.assertIn("No client file", window.client_label.cget("text"))
                self.assertTrue(window.signin_button.instate(["disabled"]))  # link the client first
                cc = window._groups["email"][0]
                window.vars["email_alerts"].set(False)
                root.update()
                self.assertTrue(cc.instate(["disabled"]))
                window.vars["popup_position"].set("windows")  # banner-only options do not apply
                root.update()
                self.assertTrue(all(w.instate(["disabled"]) for w in window._groups["banners"]))
                window.vars["popup_position"].set("top-right")
                window.vars["alert_on"].set("all")
                window.vars["secs.chat"].set("x")
                window.vars["stay.chat"].set(False)
                window.save()
                self.assertIn("whole number", window.message.cget("text"))  # stays open, says why
                window.vars["secs.chat"].set("8")
                window.save()
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass  # save() already closed it
            saved = json.loads((Path(tmp) / "config.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["alert_on"], saved["email_alerts"], saved["banner_seconds"]["chat"]), ("all", False, 8))


if __name__ == "__main__":
    unittest.main()
