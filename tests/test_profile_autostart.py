from pathlib import Path
import tempfile
import unittest

from clipagent.profile import load_profile_context, save_user_profile


class ProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name) / "state"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_profile_saves_and_loads_concise_style_memory(self) -> None:
        self.assertEqual(load_profile_context(self.state_dir), "")
        path = save_user_profile(
            self.state_dir,
            name="Pawan Kumar",
            role="Staff AI Engineer",
            tone="concise, warm, action-oriented",
            signoff="Best,\nPawan",
            notes="Prefer morning meetings between 10am-12pm IST.",
        )
        self.assertTrue(path.is_file())
        loaded = load_profile_context(self.state_dir)
        self.assertIn("Pawan Kumar", loaded)
        self.assertIn("concise, warm, action-oriented", loaded)
        self.assertIn("10am-12pm IST", loaded)


if __name__ == "__main__":
    unittest.main()
