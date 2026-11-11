import json
from pathlib import Path
import tempfile
import unittest

from clipagent.settings import load_user_settings, save_user_settings


class SettingsTests(unittest.TestCase):
    def test_user_settings_roundtrip_and_muted_apps_management(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            # Pre-seed stale legacy keys to ensure they are cleanly ignored/stripped
            (state_dir / "settings.json").write_text(
                json.dumps({"paused": False, "github_repo": "old/repo", "email_target": "gmail"}),
                encoding="utf-8",
            )
            defaults = load_user_settings(state_dir)
            self.assertFalse(defaults["paused"])
            self.assertEqual(defaults["calendar_target"], "apple-calendar")
            self.assertEqual(defaults["ignored_apps"], [])
            self.assertNotIn("github_repo", defaults)

            save_user_settings(
                state_dir,
                paused=True,
                calendar_target="gcal",
                ignore_app="Slack",
            )
            save_user_settings(state_dir, ignore_app="Discord")
            reloaded = load_user_settings(state_dir)
            self.assertTrue(reloaded["paused"])
            self.assertEqual(reloaded["calendar_target"], "gcal")
            self.assertEqual(reloaded["ignored_apps"], ["Discord", "Slack"])

            save_user_settings(state_dir, unignore_app="slack")
            self.assertEqual(load_user_settings(state_dir)["ignored_apps"], ["Discord"])

            save_user_settings(state_dir, paused=False, clear_ignored_apps=True)
            cleared = load_user_settings(state_dir)
            self.assertFalse(cleared["paused"])
            self.assertEqual(cleared["ignored_apps"], [])


if __name__ == "__main__":
    unittest.main()
