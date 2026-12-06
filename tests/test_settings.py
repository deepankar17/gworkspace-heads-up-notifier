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


@unittest.skipUnless(os.environ.get("GCHAT_UI_TESTS") == "1", "opens a real window; set GCHAT_UI_TESTS=1")
class SettingsWindowTests(unittest.TestCase):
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
