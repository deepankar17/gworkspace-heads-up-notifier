import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load_setup_main():
    """packaging/setup_main.py by path (a "packaging" package from PyPI may shadow the folder)."""
    spec = importlib.util.spec_from_file_location("setup_main", ROOT / "packaging" / "setup_main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(sys.platform == "win32", "the Windows installer")
class QuietFailureTests(unittest.TestCase):
    def test_a_failed_quiet_run_starts_the_app_again_and_leaves_a_note(self):
        setup = load_setup_main()
        with tempfile.TemporaryDirectory() as tmp:
            install, data = Path(tmp) / "Programs", Path(tmp) / "data"
            install.mkdir()
            (install / setup.EXE).write_bytes(b"MZ")  # the copy that was running
            with mock.patch.object(setup, "INSTALL_DIR", install), mock.patch.object(setup, "DATA_DIR", data), \
                 mock.patch.object(setup, "SETUP_ERROR_FILE", data / "setup-error.txt"), \
                 mock.patch.object(setup, "stop_app") as stop, \
                 mock.patch.object(setup, "remove_previous_install", return_value=None), \
                 mock.patch.object(setup, "replace_files", side_effect=RuntimeError("The running copy could not be closed.")), \
                 mock.patch.object(setup, "message") as message, \
                 mock.patch.object(setup.subprocess, "Popen") as popen:
                self.assertEqual(setup.main(["/quiet"]), 2)
                note = (data / "setup-error.txt").read_text(encoding="utf-8")
        stop.assert_called_once()
        message.assert_not_called()  # quiet: no window
        self.assertEqual(popen.call_args.args[0], [str(install / setup.EXE)])
        self.assertEqual(note, "The running copy could not be closed.")


if __name__ == "__main__":
    unittest.main()
