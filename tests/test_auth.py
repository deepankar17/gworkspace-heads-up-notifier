import sys
import unittest
import webbrowser
from unittest import mock

from gchat_notifier import auth

if sys.platform == "win32":
    from gchat_notifier import dpapi


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI; macOS: test_macos.KeychainTests")
class DpapiTests(unittest.TestCase):
    def test_round_trip_and_ciphertext_differs(self):
        secret = b'{"refresh_token": "1//abc"}'
        sealed = dpapi.protect(secret)
        self.assertNotIn(b"refresh_token", sealed)
        self.assertEqual(dpapi.unprotect(sealed), secret)

    def test_tampered_blob_rejected(self):
        sealed = bytearray(dpapi.protect(b"x" * 64))
        sealed[-5] ^= 0xFF
        with self.assertRaises(OSError):
            dpapi.unprotect(bytes(sealed))


class ChromeBrowserTests(unittest.TestCase):
    def test_sign_in_page_opens_in_chat_profile(self):
        cfg = {"chat_pwa": {"chrome": __file__, "profile": "Profile 3", "app_id": "a" * 32}}
        name = auth._chrome_browser(cfg)
        with mock.patch("subprocess.Popen") as popen:
            webbrowser.get(name).open("https://accounts.google.com/o/oauth2/auth?x=1")
        self.assertEqual(popen.call_args.args[0],
                         [__file__, "--profile-directory=Profile 3",
                          "https://accounts.google.com/o/oauth2/auth?x=1"])

    def test_missing_chrome_uses_default_browser(self):
        self.assertIsNone(auth._chrome_browser({"chat_pwa": {"chrome": r"C:\nope\chrome.exe"}}))

    def test_missing_client_file_is_clear_error(self):
        with mock.patch.object(auth, "CLIENT_SECRET_FILE") as path:
            path.exists.return_value = False
            with self.assertRaises(auth.SignInError):
                auth.sign_in({})



class ReadmeScopesTests(unittest.TestCase):
    def test_readme_lists_every_scope_the_app_asks_for(self):
        from pathlib import Path

        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        missing = [scope for scope in auth.SCOPES if scope.rsplit("/", 1)[-1] not in readme]
        self.assertEqual(missing, [], "add these to the README set-up prompt and steps")

    def test_settings_guide_link_points_at_a_readme_heading(self):
        import re
        from pathlib import Path

        from gchat_notifier.settings import SETUP_GUIDE_URL

        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        # GitHub's heading anchors: lower case, punctuation dropped, spaces to hyphens
        anchors = {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-")
                   for h in re.findall(r"^#+ (.+)$", readme, flags=re.M)}
        self.assertIn(SETUP_GUIDE_URL.split("#", 1)[1], anchors, "the Settings window links to this heading")


if __name__ == "__main__":
    unittest.main()
