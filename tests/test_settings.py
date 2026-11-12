import json
from pathlib import Path
import tempfile
import unittest

from clipagent.env import mask_api_key, upsert_dotenv_vars
from clipagent.settings import (
    DEFAULT_STATE_DIR_STR,
    default_state_dir,
    load_user_settings,
    migrate_legacy_state_dir_if_needed,
    save_user_settings,
)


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

    def test_default_state_dir_is_tori_and_migrates_legacy_clipagent_once(self) -> None:
        self.assertEqual(DEFAULT_STATE_DIR_STR, "~/.tori")
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            legacy = fake_home / ".clipagent"
            legacy.mkdir()
            (legacy / "settings.json").write_text(
                json.dumps({"paused": False, "calendar_target": "gcal", "ignored_apps": ["Slack"]}),
                encoding="utf-8",
            )
            (legacy / "ui_state.json").write_text(
                json.dumps({"x": 386, "y": 737, "show_owl": True}),
                encoding="utf-8",
            )
            tori_dir = default_state_dir(fake_home)
            self.assertEqual(tori_dir, fake_home / ".tori")
            migrate_legacy_state_dir_if_needed(tori_dir, home=fake_home)
            self.assertTrue((tori_dir / "settings.json").is_file())
            self.assertTrue((tori_dir / "ui_state.json").is_file())
            loaded = load_user_settings(tori_dir)
            self.assertEqual(loaded["calendar_target"], "gcal")
            self.assertEqual(loaded["ignored_apps"], ["Slack"])

    def test_preferred_backend_model_and_secure_dotenv_upsert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            saved = save_user_settings(
                state_dir,
                preferred_backend="gemini",
                preferred_model="gemini-2.5-flash",
            )
            self.assertEqual(saved["preferred_backend"], "gemini")
            self.assertEqual(saved["preferred_model"], "gemini-2.5-flash")

            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["preferred_backend"], "gemini")
            self.assertEqual(reloaded["preferred_model"], "gemini-2.5-flash")

            # Clear model override and fall back to auto when invalid backend passed
            reset = save_user_settings(
                state_dir,
                preferred_backend="unknown-backend",
                preferred_model="",
            )
            self.assertEqual(reset["preferred_backend"], "auto")
            self.assertEqual(reset["preferred_model"], "")

            env_file = state_dir / ".env"
            target_env: dict[str, str] = {}
            upsert_dotenv_vars(
                env_file,
                {"GEMINI_API_KEY": "AIzaSyTestSecretKey9876"},
                environ=target_env,
            )
            self.assertEqual(target_env["GEMINI_API_KEY"], "AIzaSyTestSecretKey9876")
            self.assertEqual(mask_api_key("AIzaSyTestSecretKey9876"), "AIza••••9876")
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

            upsert_dotenv_vars(env_file, {"GEMINI_API_KEY": None}, environ=target_env)
            self.assertNotIn("GEMINI_API_KEY", target_env)
            self.assertEqual(env_file.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
