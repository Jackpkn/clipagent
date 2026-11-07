from pathlib import Path
import tempfile
import unittest

from clipagent.settings import load_user_settings, save_user_settings


class SettingsTests(unittest.TestCase):
    def test_user_settings_roundtrip_and_pause_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            defaults = load_user_settings(state_dir)
            self.assertFalse(defaults["paused"])
            self.assertEqual(defaults["email_target"], "apple-mail")

            save_user_settings(
                state_dir,
                paused=True,
                email_target="gmail",
                calendar_target="gcal",
                issue_target="github",
                github_repo="acme/api",
            )
            reloaded = load_user_settings(state_dir)
            self.assertTrue(reloaded["paused"])
            self.assertEqual(reloaded["email_target"], "gmail")
            self.assertEqual(reloaded["calendar_target"], "gcal")
            self.assertEqual(reloaded["github_repo"], "acme/api")


if __name__ == "__main__":
    unittest.main()
