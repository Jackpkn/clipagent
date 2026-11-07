from pathlib import Path
import tempfile
import unittest

from clipagent.autostart import (
     LAUNCH_AGENT_LABEL,
    autostart_status,
    disable_autostart,
    enable_autostart,
)
from clipagent.profile import load_profile_context, save_user_profile


class ProfileAndAutostartTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / "state"
        self.agents_dir = self.root / "LaunchAgents"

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

    def test_autostart_creates_and_removes_launch_agent_plist(self) -> None:
        fake_bin = self.root / "clipagent-menubar"
        fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

        initial = autostart_status(agents_dir=self.agents_dir)
        self.assertFalse(initial["enabled"])

        plist_path = enable_autostart(
            menubar_bin=fake_bin,
            state_dir=self.state_dir,
            agents_dir=self.agents_dir,
            run_launchctl=False,
        )
        self.assertTrue(plist_path.is_file())
        xml = plist_path.read_text(encoding="utf-8")
        self.assertIn(LAUNCH_AGENT_LABEL, xml)
        self.assertIn(str(fake_bin), xml)

        active = autostart_status(agents_dir=self.agents_dir)
        self.assertTrue(active["enabled"])

        removed = disable_autostart(agents_dir=self.agents_dir, run_launchctl=False)
        self.assertTrue(removed)
        self.assertFalse(plist_path.exists())


if __name__ == "__main__":
    unittest.main()
