from pathlib import Path
import subprocess
import tempfile
import unittest

from clipagent.menubar import (
    default_menubar_binary_path,
    load_user_settings,
    save_user_settings,
)


class MenubarTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_user_settings_roundtrip_and_pause_toggle(self) -> None:
        initial = load_user_settings(self.state_dir)
        self.assertFalse(initial["paused"])
        self.assertEqual(initial["email_target"], "apple-mail")
        self.assertEqual(initial["calendar_target"], "apple-calendar")

        updated = save_user_settings(
            self.state_dir,
            paused=True,
            email_target="gmail",
            calendar_target="gcal",
        )
        self.assertTrue(updated["paused"])
        reloaded = load_user_settings(self.state_dir)
        self.assertEqual(reloaded["email_target"], "gmail")
        self.assertEqual(reloaded["calendar_target"], "gcal")
        self.assertTrue(reloaded["paused"])

    def test_compiled_swift_menubar_binary_passes_self_test(self) -> None:
        bin_path = default_menubar_binary_path()
        self.assertTrue(bin_path.is_file(), f"Expected compiled menubar binary at {bin_path}")
        proc = subprocess.run(
            [str(bin_path), "--self-test", "--state-dir", str(self.state_dir)],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("MENUBAR_SELF_TEST_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
