from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from clipagent.cli import main
from clipagent.env import load_dotenv_file


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return (code, buf.getvalue())

    def test_simulate_blocks_muted_apps_and_password_managers_before_routing(self) -> None:
        self._run_cli(["settings", "--ignore-app", "Discord", "--state-dir", str(self.state_dir)])
        code, out = self._run_cli(
            [
                "simulate",
                "Remind me to check server logs",
                "--app",
                "Discord",
                "--backend",
                "rules",
                "--state-dir",
                str(self.state_dir),
                "--json",
            ]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertFalse(payload["gate"]["allowed"])
        self.assertEqual(payload["gate"]["reason"], "blocked_app")
        self.assertIsNone(payload["decision"])

    def test_simulate_executes_todo_and_history_and_undo_work(self) -> None:
        code, out = self._run_cli(
            [
                "simulate",
                "Remind me to send Q4 investor metrics tomorrow morning",
                "--app",
                "WhatsApp",
                "--backend",
                "rules",
                "--execute",
                "--no-macos",
                "--state-dir",
                str(self.state_dir),
                "--json",
            ]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["decision"]["intent"], "todo_task")
        self.assertEqual(payload["action"]["status"], "created_todo")

        hist_code, hist_out = self._run_cli(
            ["history", "--state-dir", str(self.state_dir), "--limit", "5"]
        )
        self.assertEqual(hist_code, 0)
        self.assertIn("created_todo", hist_out)
        self.assertIn("WhatsApp", hist_out)

        undo_code, undo_out = self._run_cli(
            ["undo", "--no-macos", "--state-dir", str(self.state_dir)]
        )
        self.assertEqual(undo_code, 0)
        self.assertIn("Undid created_todo", undo_out)

    def test_doctor_and_settings_commands(self) -> None:
        code, out = self._run_cli(["doctor", "--json", "--state-dir", str(self.state_dir)])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertIn("native_clipprobe", report)
        self.assertIn("vertex_ready", report)
        self.assertEqual(report["default_model"], "gemini-4-argon")

        set_code, _ = self._run_cli(
            [
                "settings",
                "--calendar-target",
                "gcal",
                "--ignore-app",
                "Telegram",
                "--pause",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(set_code, 0)
        cfg = json.loads((self.state_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["calendar_target"], "gcal")
        self.assertEqual(cfg["ignored_apps"], ["Telegram"])
        self.assertTrue(cfg["paused"])

        # Bare `tori settings` (no flags) reads settings without touching/creating settings.json on empty dir
        from clipagent.cli import build_parser

        parsed = build_parser().parse_args(["settings"])
        self.assertEqual(parsed.state_dir, "~/.tori")
        empty_dir = self.state_dir / "readonly_check"
        empty_dir.mkdir()
        ro_code, ro_out = self._run_cli(["settings", "--state-dir", str(empty_dir)])
        self.assertEqual(ro_code, 0)
        self.assertFalse((empty_dir / "settings.json").exists())
        self.assertFalse(json.loads(ro_out)["paused"])

    def test_dotenv_loader_populates_missing_env_without_overriding_existing_vars(self) -> None:
        env_path = self.state_dir / ".env"
        env_path.write_text(
            "GOOGLE_CLOUD_PROJECT=aisre-509712\nGEMINI_MODEL=gemini-4-argon\n",
            encoding="utf-8",
        )
        target_env = {"GEMINI_MODEL": "custom-override"}
        load_dotenv_file(env_path, environ=target_env)
        self.assertEqual(target_env["GOOGLE_CLOUD_PROJECT"], "aisre-509712")
        self.assertEqual(target_env["GEMINI_MODEL"], "custom-override")


if __name__ == "__main__":
    unittest.main()
