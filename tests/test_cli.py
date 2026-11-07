import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from clipagent.cli import main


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

    def test_simulate_blocks_secrets_at_gatekeeper_before_routing(self) -> None:
        code, out = self._run_cli(
            [
                "simulate",
                "sk-proj-abcdef1234567890abcdef1234567890",
                "--app",
                "Slack",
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
        self.assertEqual(payload["gate"]["reason"], "secret_detected")
        self.assertIsNone(payload["decision"])

    def test_simulate_executes_todo_and_history_lists_audit_record(self) -> None:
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

    def test_doctor_outputs_valid_readiness_json(self) -> None:
        code, out = self._run_cli(["doctor", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertIn("native_clipprobe", report)
        self.assertIn("antigravity_sdk", report)
        self.assertIn("gemini_api_key_set", report)
        self.assertEqual(report["default_model"], "gemini-4-argon")

    def test_dotenv_loader_populates_missing_env_without_overriding_existing_vars(self) -> None:
        from clipagent.env import load_dotenv_file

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

