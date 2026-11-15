from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from clipagent.cli import _poll_clipboard_safely, collect_doctor_report, main
from clipagent.env import load_dotenv_file
from clipagent.memory_client import MemoryClient


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        import os

        self._saved_gemini_key = os.environ.get("GEMINI_API_KEY")
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        import os

        if self._saved_gemini_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = self._saved_gemini_key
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

        ai_code, ai_out = self._run_cli(
            [
                "settings",
                "--backend",
                "gemini",
                "--model",
                "gemini-2.5-flash",
                "--api-key",
                "AIzaSyCliKey11223344",
                "--state-dir",
                str(self.state_dir),
            ]
        )
        self.assertEqual(ai_code, 0)
        ai_payload = json.loads(ai_out)
        self.assertEqual(ai_payload["preferred_backend"], "gemini")
        self.assertEqual(ai_payload["preferred_model"], "gemini-2.5-flash")
        self.assertEqual(ai_payload["api_key_hint"], "AIza••••3344")
        self.assertIn('GEMINI_API_KEY="AIzaSyCliKey11223344"', (self.state_dir / ".env").read_text(encoding="utf-8"))

        clr_code, clr_out = self._run_cli(
            ["settings", "--clear-api-key", "--state-dir", str(self.state_dir)]
        )
        self.assertEqual(clr_code, 0)
        self.assertNotIn("api_key_hint", json.loads(clr_out))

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

    def test_poll_clipboard_safely_absorbs_timeout_and_throttles_warnings(self) -> None:
        class _HangingTracker:
            def poll(self):
                raise subprocess.TimeoutExpired(cmd=["clipprobe"], timeout=3.0)

        out = io.StringIO()
        with redirect_stdout(out):
            polled1, warn_ts1 = _poll_clipboard_safely(
                _HangingTracker(),
                on_demand=False,
                last_warn_mono=0.0,
                now_mono=100.0,
                warn_cooldown_sec=10.0,
            )
            polled2, warn_ts2 = _poll_clipboard_safely(
                _HangingTracker(),
                on_demand=False,
                last_warn_mono=warn_ts1,
                now_mono=103.0,
                warn_cooldown_sec=10.0,
            )
            polled3, warn_ts3 = _poll_clipboard_safely(
                _HangingTracker(),
                on_demand=False,
                last_warn_mono=warn_ts2,
                now_mono=111.0,
                warn_cooldown_sec=10.0,
            )
        self.assertIsNone(polled1)
        self.assertIsNone(polled2)
        self.assertIsNone(polled3)
        self.assertEqual(warn_ts1, 100.0)
        self.assertEqual(warn_ts2, 100.0)
        self.assertEqual(warn_ts3, 111.0)
        self.assertEqual(out.getvalue().count("Clipboard poll failed cleanly"), 2)

        class _OkTracker:
            def poll(self):
                return ("snap", "single_copy")

        ok_res, ok_ts = _poll_clipboard_safely(_OkTracker(), on_demand=False, last_warn_mono=111.0, now_mono=112.0)
        self.assertEqual(ok_res, ("snap", "single_copy"))
        self.assertEqual(ok_ts, 111.0)

    def test_collect_doctor_report_includes_pime_brain_metrics(self) -> None:
        def _fake_probe_json(url: str, timeout: float = 0.4):
            if url.endswith("/v1/health"):
                return {
                    "status": "healthy",
                    "service": "pime-brain",
                    "events_count": 7,
                    "memories_count": 3,
                }
            return None

        with (
            patch("clipagent.cli._probe_http", return_value=True),
            patch("clipagent.cli._probe_json", side_effect=_fake_probe_json),
        ):
            report = collect_doctor_report(self.state_dir)

        self.assertTrue(report["pime_brain_reachable"])
        self.assertEqual(report["pime_events_count"], 7)
        self.assertEqual(report["pime_memories_count"], 3)

        with (
            patch("clipagent.cli._probe_http", return_value=False),
            patch("clipagent.cli._probe_json", return_value=None),
        ):
            offline = collect_doctor_report(self.state_dir)

        self.assertFalse(offline["pime_brain_reachable"])
        self.assertIsNone(offline["pime_events_count"])
        self.assertIsNone(offline["pime_memories_count"])

    def test_memory_client_retrieve_context_formats_recent_events(self) -> None:
        client = MemoryClient(pime_dir=self.state_dir)
        payload = {
            "query": "staging port",
            "l0_brief": "",
            "l1_brief": "",
            "confirmed_facts": [],
            "active_hypotheses": [],
            "world_claims": [],
            "procedural_skills": [],
            "recent_events": [
                {
                    "title": "Staging note",
                    "snippet": "Staging deploy port is 9443",
                }
            ],
        }
        with patch.object(client, "_request", return_value=payload):
            ctx = client.retrieve_context("What is staging port?")
        self.assertIsNotNone(ctx)
        assert ctx is not None
        self.assertIn("Recent Observations:", ctx)
        self.assertIn("Staging note: Staging deploy port is 9443", ctx)


if __name__ == "__main__":
    unittest.main()
