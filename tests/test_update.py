import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from gchat_notifier import update

SETUP = b"MZ pretend installer"
SHA = hashlib.sha256(SETUP).hexdigest()
URL = update.DOWNLOAD_PREFIX + "v9.0.0/" + update.SETUP_ASSET


def answer(status=200, data=None, chunks=(SETUP,)):
    response = mock.MagicMock(status_code=status)
    response.json.return_value = data
    response.iter_content.return_value = list(chunks)
    response.__enter__.return_value = response
    return response


def release_json(tag="v9.0.0", url=URL, digest="sha256:" + SHA, name=update.SETUP_ASSET):
    return {"tag_name": tag, "assets": [
        {"name": "GWorkspaceHeadsUpNotifier-portable.zip", "browser_download_url": update.DOWNLOAD_PREFIX + "x.zip"},
        {"name": name, "browser_download_url": url, "digest": digest}]}


class VersionTests(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertEqual(update.parse_version("v1.10.0"), (1, 10, 0))
        self.assertTrue(update.is_newer("1.10.0", than="1.9.3"))
        self.assertFalse(update.is_newer("1.2.0", than="1.2.0"))
        self.assertFalse(update.is_newer("1.1.9", than="1.2.0"))
        for odd in ("1.2", "v1.2.0-beta", "", None, "1.2.0; rm"):
            self.assertIsNone(update.parse_version(odd))
            self.assertFalse(update.is_newer(odd, than="0.0.1"))  # never offered


class LatestTests(unittest.TestCase):
    def test_reads_the_version_and_a_checkable_installer(self):
        get = mock.Mock(return_value=answer(data=release_json()))
        release = update.latest(get)
        self.assertEqual(release, update.Release("9.0.0", update.release_page("9.0.0"), URL, SHA))
        self.assertEqual(get.call_args.args[0], update.LATEST_API)
        self.assertNotIn("Authorization", get.call_args.kwargs["headers"])  # no sign-in, nothing personal

    def test_an_installer_from_elsewhere_or_without_a_checksum_is_not_offered(self):
        for json in (release_json(url="https://example.com/" + update.SETUP_ASSET),
                     release_json(url="https://github.com/someone-else/repo/releases/download/v9.0.0/x.exe"),
                     release_json(digest=""), release_json(digest="md5:abc"), release_json(name="Other.exe")):
            release = update.latest(mock.Mock(return_value=answer(data=json)))
            self.assertEqual((release.version, release.setup_url), ("9.0.0", ""))  # told, but only the page
            self.assertFalse(update.can_install(release))

    def test_github_trouble_is_said_in_words(self):
        cases = [(mock.Mock(side_effect=requests.ConnectionError()), "could not be reached"),
                 (mock.Mock(return_value=answer(status=403)), "returned 403"),
                 (mock.Mock(return_value=answer(data=["x"])), "not understood"),
                 (mock.Mock(return_value=answer(data={"tag_name": "nightly"})), "not understood")]
        for get, words in cases:
            with self.assertRaisesRegex(update.UpdateError, words):
                update.latest(get)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "update"
        self.release = update.Release("9.0.0", "page", URL, SHA)

    def test_saved_only_when_the_checksum_matches(self):
        setup = update.download(self.release, self.folder, mock.Mock(return_value=answer(chunks=[SETUP[:5], SETUP[5:]])))
        self.assertEqual(setup.read_bytes(), SETUP)
        with self.assertRaisesRegex(update.UpdateError, "checksum"):
            update.download(self.release, self.folder, mock.Mock(return_value=answer(chunks=[b"tampered"])))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), [update.SETUP_ASSET])  # no .part left

    def test_failed_or_oversized_downloads_leave_nothing(self):
        with mock.patch.object(update, "MAX_SETUP_BYTES", 4), self.assertRaisesRegex(update.UpdateError, "larger"):
            update.download(self.release, self.folder, mock.Mock(return_value=answer()))
        with self.assertRaisesRegex(update.UpdateError, "returned 404"):
            update.download(self.release, self.folder, mock.Mock(return_value=answer(status=404)))
        with self.assertRaisesRegex(update.UpdateError, "stopped"):
            update.download(self.release, self.folder, mock.Mock(side_effect=requests.Timeout()))
        self.assertEqual(list(self.folder.iterdir()), [])


class InstallTests(unittest.TestCase):
    def test_one_click_only_for_the_installed_windows_app(self):
        release = update.Release("9.0.0", "page", URL, SHA)
        installed, portable = update.config.INSTALL_DIR, Path(tempfile.gettempdir()) / "portable"
        for mac, here, rel, expected in [(False, installed, release, True),
                                         (False, installed, update.Release("9.0.0", "page"), False),
                                         (False, portable, release, False),
                                         (False, None, release, False),  # run from source
                                         (True, installed, release, False)]:
            with mock.patch.object(update.config, "MAC", mac), \
                 mock.patch.object(update.osutil, "install_dir", return_value=here):  # the running copy's folder
                self.assertEqual(update.can_install(rel), expected, (mac, here, rel))

    def test_installer_runs_quietly_and_keeps_the_start_at_sign_in_choice(self):
        setup = Path(tempfile.gettempdir()) / update.SETUP_ASSET
        with mock.patch.object(update.subprocess, "Popen") as popen:
            update.run_installer(setup, startup=True)
            update.run_installer(setup, startup=False)
        self.assertEqual([c.args[0] for c in popen.call_args_list],
                         [[str(setup), "/quiet"], [str(setup), "/quiet", "/nostartup"]])

    def test_every_failure_to_install_is_said_in_words(self):
        release = update.Release("9.0.0", "page", URL, SHA)
        checksum = update.UpdateError("The download did not match GitHub's checksum")
        with mock.patch.object(update, "download", side_effect=checksum), \
             self.assertRaises(update.UpdateError) as caught:
            update.install_release(release)
        self.assertIs(caught.exception, checksum)  # already in words: as it is
        for error in (ValueError("odd"), PermissionError(13, "Access is denied")):
            with mock.patch.object(update, "download", side_effect=error), self.assertLogs(update.log, "ERROR"), \
                 self.assertRaisesRegex(update.UpdateError,
                                        rf"^The installer could not be saved or started \({type(error).__name__}\)$"):
                update.install_release(release)

    def test_one_update_at_a_time_across_the_tray_and_settings(self):
        release = update.Release("9.0.0", "page", URL, SHA)
        other = update.osutil.acquire_single_instance(update.UPDATE_LOCK)  # the other process is downloading
        self.assertIsNotNone(other)
        try:
            with mock.patch.object(update, "download") as download, \
                 self.assertRaisesRegex(update.UpdateError, "^An update is already running$"):
                update.install_release(release)
            download.assert_not_called()
        finally:
            update.osutil.release_single_instance(other)
        with mock.patch.object(update, "download", side_effect=update.UpdateError("The download stopped (Timeout)")):
            for _ in range(2):  # a failed try lets go of the lock: the next one may download again
                with self.assertRaisesRegex(update.UpdateError, "stopped"):
                    update.install_release(release)

    def test_a_lock_that_cannot_be_taken_is_still_said_in_words(self):
        release = update.Release("9.0.0", "page", URL, SHA)
        with mock.patch.object(update.osutil, "acquire_single_instance", side_effect=OSError(13, "denied")), \
             mock.patch.object(update.osutil, "release_single_instance") as release_lock, \
             self.assertLogs(update.log, "ERROR"), \
             self.assertRaisesRegex(update.UpdateError, r"could not be saved or started \(PermissionError\)"):
            update.install_release(release)
        release_lock.assert_not_called()  # nothing was taken


class InstallerErrorTests(unittest.TestCase):
    def test_the_installers_note_is_read_once(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(update.config, "SETUP_ERROR_FILE", Path(tmp) / "setup-error.txt") as note:
            self.assertIsNone(update.installer_error())
            note.write_text("The running copy could not be closed.\n", encoding="utf-8")
            self.assertEqual(update.installer_error(), "The running copy could not be closed")  # no ".."
            self.assertFalse(note.exists())
            self.assertIsNone(update.installer_error())


class PreviousVersionTests(unittest.TestCase):
    def test_tells_once_which_version_ran_before(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(update, "VERSION_FILE", Path(tmp) / "version.txt"), \
             mock.patch.object(update, "__version__", "1.3.0"):
            self.assertIsNone(update.previous_version())  # first run: nothing to say
            (Path(tmp) / "version.txt").write_text("1.2.0", encoding="utf-8")
            self.assertEqual(update.previous_version(), "1.2.0")
            self.assertIsNone(update.previous_version())  # said once


if __name__ == "__main__":
    unittest.main()
