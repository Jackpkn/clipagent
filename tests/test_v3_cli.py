import base64
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from clipagent.cli import main


class V3CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / "state"
        self.agents_dir = self.root / "LaunchAgents"
        self.png_path = self.root / "flyer.png"
        self.png_path.write_bytes(
            base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            )
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return (code, buf.getvalue())

    def test_profile_and_autostart_cli_subcommands(self) -> None:
        code, _ = self._run_cli(
            [
                "profile",
                "set",
                "--name",
                "Pawan Kumar",
                "--role",
                "AI Systems Builder",
                "--tone",
                "concise, direct",
                "--signoff",
                "Cheers, Pawan",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(code, 0)

        show_code, show_out = self._run_cli(
            ["profile", "show", "--state-dir", str(self.state_dir)]
        )
        self.assertEqual(show_code, 0)
        self.assertIn("Pawan Kumar", show_out)
        self.assertIn("Cheers, Pawan", show_out)

        en_code, _ = self._run_cli(
            [
                "autostart",
                "enable",
                "--agents-dir",
                str(self.agents_dir),
                "--no-launchctl",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(en_code, 0)

        st_code, st_out = self._run_cli(
            ["autostart", "status", "--agents-dir", str(self.agents_dir), "--json"]
        )
        self.assertEqual(st_code, 0)
        self.assertTrue(json.loads(st_out)["enabled"])

        dis_code, _ = self._run_cli(
            ["autostart", "disable", "--agents-dir", str(self.agents_dir), "--no-launchctl"]
        )
        self.assertEqual(dis_code, 0)

    def test_simulate_image_and_chat_reply_and_issue_settings(self) -> None:
        img_code, img_out = self._run_cli(
            [
                "simulate-image",
                str(self.png_path),
                "--app",
                "Preview",
                "--backend",
                "rules",
                "--execute",
                "--no-macos",
                "--state-dir",
                str(self.state_dir),
                "--json",
            ]
        )
        self.assertEqual(img_code, 0)
        img_res = json.loads(img_out)
        self.assertTrue(img_res["gate"]["allowed"])
        self.assertEqual(img_res["gate"]["reason"], "passed_image")
        self.assertEqual(img_res["action"]["status"], "saved_note")

        chat_code, chat_out = self._run_cli(
            [
                "simulate",
                "Hey are you free for a quick sync on the v0.3 release?",
                "--app",
                "Slack",
                "--backend",
                "rules",
                "--execute",
                "--no-macos",
                "--state-dir",
                str(self.state_dir),
                "--json",
            ]
        )
        self.assertEqual(chat_code, 0)
        chat_res = json.loads(chat_out)
        self.assertEqual(chat_res["decision"]["intent"], "chat_reply")
        self.assertEqual(chat_res["action"]["status"], "copied_chat_reply")

        set_code, _ = self._run_cli(
            [
                "settings",
                "--issue-target",
                "github",
                "--github-repo",
                "pawankumar/clipagent",
                "--linear-team",
                "ENG",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(set_code, 0)
        cfg = json.loads((self.state_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["issue_target"], "github")
        self.assertEqual(cfg["github_repo"], "pawankumar/clipagent")
        self.assertEqual(cfg["linear_team"], "ENG")

        doc_code, doc_out = self._run_cli(
            ["doctor", "--json", "--state-dir", str(self.state_dir)]
        )
        self.assertEqual(doc_code, 0)
        doc = json.loads(doc_out)
        self.assertIn("native_hud", doc)
        self.assertIn("profile_configured", doc)
        self.assertFalse(doc["profile_configured"])


if __name__ == "__main__":
    unittest.main()
