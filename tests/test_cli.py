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
        code, out = self._run_cli(["doctor", "--json", "--state-dir", str(self.state_dir)])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertIn("native_clipprobe", report)
        self.assertIn("native_menubar", report)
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

    def test_contacts_cli_and_gmail_target_resolve_recipient_end_to_end(self) -> None:
        code, _ = self._run_cli(
            [
                "contacts",
                "add",
                "Rahul Verma",
                "rahul@acme.io",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(code, 0)

        list_code, list_out = self._run_cli(
            ["contacts", "list", "--state-dir", str(self.state_dir)]
        )
        self.assertEqual(list_code, 0)
        self.assertIn("Rahul Verma", list_out)
        self.assertIn("rahul@acme.io", list_out)

        sim_code, sim_out = self._run_cli(
            [
                "simulate",
                "Please email Rahul the signed Q4 report",
                "--backend",
                "rules",
                "--email-target",
                "gmail",
                "--execute",
                "--no-macos",
                "--state-dir",
                str(self.state_dir),
                "--json",
            ]
        )
        self.assertEqual(sim_code, 0)
        res = json.loads(sim_out)
        self.assertEqual(res["action"]["status"], "staged_email_draft")
        saved_draft = json.loads((self.state_dir / "drafts.jsonl").read_text(encoding="utf-8").strip())
        self.assertEqual(saved_draft["recipient"], "rahul@acme.io")
        self.assertEqual(saved_draft["target"], "gmail")

    def test_undo_and_settings_cli_commands(self) -> None:
        self._run_cli(
            [
                "simulate",
                "Remind me to rotate staging keys before Friday",
                "--backend",
                "rules",
                "--execute",
                "--no-macos",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        undo_code, undo_out = self._run_cli(
            ["undo", "--no-macos", "--state-dir", str(self.state_dir)]
        )
        self.assertEqual(undo_code, 0)
        self.assertIn("Undid created_todo", undo_out)

        set_code, _ = self._run_cli(
            [
                "settings",
                "--email-target",
                "gmail",
                "--calendar-target",
                "gcal",
                "--pause",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(set_code, 0)
        cfg = json.loads((self.state_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["email_target"], "gmail")
        self.assertEqual(cfg["calendar_target"], "gcal")
        self.assertTrue(cfg["paused"])


if __name__ == "__main__":
    unittest.main()
