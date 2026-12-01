import sys
import unittest
from pathlib import Path
from unittest import mock

if sys.platform != "win32":
    raise unittest.SkipTest("Windows set-up (registry, shortcuts); macOS: test_install_mac")

import winreg  # noqa: E402

from gchat_notifier import install, winutil  # noqa: E402

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome_proxy.exe"


class ChatShortcutTests(unittest.TestCase):
    def test_reads_profile_and_app_id(self):
        pwa = install.parse_chat_shortcut(
            CHROME, '--profile-directory="Profile 2" --app-id=mdpkiolbdkhdjpekfbkbmhigcaggjagi')
        self.assertEqual(pwa, {"chrome": CHROME.replace("chrome_proxy.exe", "chrome.exe"),
                               "profile": "Profile 2", "app_id": "mdpkiolbdkhdjpekfbkbmhigcaggjagi"})

    def test_defaults_bad_values_and_non_chrome(self):
        self.assertEqual(install.parse_chat_shortcut(CHROME, "")["profile"], "Default")
        self.assertEqual(install.parse_chat_shortcut(CHROME, "--app-id=NOT-AN-ID")["app_id"], "")
        self.assertIsNone(install.parse_chat_shortcut(CHROME, "--profile-directory=..\\..\\x"))
        self.assertIsNone(install.parse_chat_shortcut(r"C:\evil\cmd.exe", "--app-id=x"))


class RegistryTests(unittest.TestCase):
    def entries(self, command, folder):
        with mock.patch.object(winutil, "install_dir", return_value=folder):
            return {(key, name): value for key, name, value in install.registry_entries(command)}

    def test_link_handler_quotes_every_part(self):
        exe = r"C:\Users\A B\Programs\GWorkspaceHeadsUpNotifier\GWorkspaceHeadsUpNotifier.exe"
        entries = self.entries([exe], folder=Path(exe).parent)
        self.assertEqual(entries[(install.PROTOCOL_KEY + r"\shell\open\command", "")], f'"{exe}" --open "%1"')
        self.assertEqual(entries[(install.UNINSTALL_KEY, "UninstallString")], f'"{exe}" --uninstall')
        self.assertEqual(entries[(install.UNINSTALL_KEY, "NoModify")], 1)

    def test_source_checkout_is_not_listed_under_installed_apps(self):
        entries = self.entries([r"C:\p\pythonw.exe", "-m", "gchat_notifier"], folder=None)
        self.assertFalse(any(key == install.UNINSTALL_KEY for key, _ in entries))
        self.assertEqual(entries[(install.PROTOCOL_KEY + r"\shell\open\command", "")],
                         r'C:\p\pythonw.exe -m gchat_notifier --open "%1"')

    def test_old_name_and_turned_off_startup_shortcuts_are_removed(self):
        old_names = {f"{name}.lnk" for name in install.OLD_DISPLAY_NAMES}
        stale = install.stale_shortcuts(install.shortcut_paths(startup=False))
        self.assertIn(install.STARTUP_LNK, stale)
        self.assertNotIn(install.MENU_LNK, stale)
        self.assertEqual({p.name for p in stale} - {install.STARTUP_LNK.name}, old_names)
        self.assertNotIn(install.STARTUP_LNK, install.stale_shortcuts(install.shortcut_paths(startup=True)))

    def test_startup_shortcut_is_optional(self):
        self.assertEqual(install.shortcut_paths(True), [install.MENU_LNK, install.STARTUP_LNK])
        self.assertEqual(install.shortcut_paths(False), [install.MENU_LNK])

    def test_uninstall_only_deletes_a_folder_that_holds_just_the_app(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / install.EXE_NAME).write_bytes(b"")
            (folder / "_internal").mkdir()
            self.assertTrue(install.only_app_files(folder))
            (folder / "my notes.txt").write_text("keep me")
            self.assertFalse(install.only_app_files(folder))

    def test_alert_id_from_before_a_rename_is_found_by_its_icon(self):
        icon = Path(r"C:\Users\A\AppData\Local\gchat-notifier\icon.png")
        registered = {"Old.Id": str(icon).upper(),  # Windows paths: case does not matter
                      "Current.Id": str(icon),  # ours now: kept
                      "Other.App": r"C:\Program Files\Other\icon.png"}  # someone else's: kept
        self.assertEqual(install.stale_app_ids(registered, current="Current.Id", icon=icon), ["Old.Id"])

    def test_delete_registry_tree_removes_a_key_with_subkeys(self):
        key = r"Software\gchat-notifier-test-delete"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + r"\a\b") as handle:
            winreg.SetValueEx(handle, "v", 0, winreg.REG_SZ, "x")
        winutil.delete_registry_tree(key)
        with self.assertRaises(FileNotFoundError):
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, key)
        winutil.delete_registry_tree(key)  # already gone: no error


if __name__ == "__main__":
    unittest.main()
