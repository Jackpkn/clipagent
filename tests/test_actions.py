import json
from pathlib import Path
import tempfile
import unittest

from clipagent.actions import ActionExecutor, escape_applescript_string, requires_shell_confirmation
from clipagent.models import IntentType, RouteDecision


class ActionExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.os_calls: list[list[str]] = []
        self.clipboard_writes: list[str] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_runner(self, cmd: list[str]) -> tuple[int, str]:
        self.os_calls.append(cmd)
        return (0, "ok")

    def test_answer_returns_explanation_without_touching_clipboard(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            clipboard_writer=self.clipboard_writes.append,
            macos_integrations=True,
            suppress_os_notifications=True,
        )
        res = executor.execute(
            RouteDecision(
                intent=IntentType.ANSWER,
                confidence=0.96,
                title="Kubernetes Overview",
                body="Kubernetes orchestrates containerized workloads.",
            ),
            source_app="Chrome",
        )
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "answered")
        self.assertEqual(self.clipboard_writes, [])

    def test_todo_task_creates_timed_apple_reminder_and_supports_undo(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            macos_integrations=True,
            suppress_os_notifications=True,
        )
        decision = RouteDecision(
            intent=IntentType.TODO_TASK,
            confidence=0.93,
            reasoning="Clear reminder",
            title="Renew staging SSL cert",
            summary="Renew staging SSL cert tomorrow morning",
            due_date="tomorrow at 9am",
        )
        res = executor.execute(decision, source_app="Slack")
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "created_todo")

        tasks_file = self.state_dir / "todos.jsonl"
        saved = json.loads(tasks_file.read_text(encoding="utf-8").strip())
        self.assertEqual(saved["title"], "Renew staging SSL cert")
        self.assertTrue(any("Reminders" in " ".join(c) and "remind me date" in " ".join(c) for c in self.os_calls))

        self.os_calls.clear()
        undone = executor.undo_last_action()
        self.assertTrue(undone.executed)
        self.assertEqual(undone.status, "undone")
        self.assertIn("Renew staging SSL cert", undone.detail)
        self.assertEqual(tasks_file.read_text(encoding="utf-8").strip(), "")
        self.assertTrue(any("Reminders" in " ".join(c) and "delete" in " ".join(c) for c in self.os_calls))

    def test_calendar_event_creates_google_and_apple_calendar_entries(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            calendar_target="both",
            macos_integrations=True,
            suppress_os_notifications=True,
        )
        decision = RouteDecision(
            intent=IntentType.CALENDAR_EVENT,
            confidence=0.90,
            title="Design Review",
            summary="Review capsule UX",
            due_date="tomorrow at 4pm",
        )
        res = executor.execute(decision, source_app="Slack")
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "scheduled_calendar_item")
        self.assertTrue(any(c[0] == "/usr/bin/open" and "calendar.google.com" in c[1] for c in self.os_calls))
        self.assertTrue(any('tell application "Calendar"' in " ".join(c) for c in self.os_calls))

    def test_chat_reply_copies_to_clipboard_and_marks_self_write(self) -> None:
        self_writes: list[str] = []
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            clipboard_writer=self.clipboard_writes.append,
            on_self_write=self_writes.append,
            macos_integrations=True,
            suppress_os_notifications=True,
        )
        res = executor.execute(
            RouteDecision(
                intent=IntentType.CHAT_REPLY,
                confidence=0.92,
                body="Sounds great, see you at 4pm!",
            ),
            source_app="Slack",
        )
        self.assertEqual(res.status, "copied_chat_reply")
        self.assertEqual(self.clipboard_writes, ["Sounds great, see you at 4pm!"])
        self.assertEqual(self_writes, ["Sounds great, see you at 4pm!"])

    def test_gmail_compose_opens_prefilled_gmail_and_reveals_selected_local_file_in_finder(self) -> None:
        fake_downloads = self.state_dir / "FakeDownloads"
        fake_downloads.mkdir(parents=True, exist_ok=True)
        arbitrary_file = fake_downloads / "PK_Profile_2026_Final.pdf"
        arbitrary_file.write_bytes(b"%PDF-1.4")

        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            attachment_search_dirs=[fake_downloads],
            macos_integrations=True,
            suppress_os_notifications=True,
        )
        res = executor.execute(
            RouteDecision(
                intent=IntentType.GMAIL_COMPOSE,
                confidence=0.96,
                title="Forward Deployed AI Engineer (#C3) — Pawan Kumar",
                body="Hey Chris,\n\nI've attached my profile for the Forward Deployed AI Engineer role.",
                recipient="chris.d@iserveworld.com",
                attachment_path=str(arbitrary_file),
            ),
            source_app="Tori",
        )
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "opened_gmail_compose")
        self.assertEqual(res.metadata["matched_file"], str(arbitrary_file.resolve()))
        self.assertIn(["/usr/bin/open", "-R", str(arbitrary_file.resolve())], self.os_calls)
        self.assertTrue(
            any(c[0] == "/usr/bin/open" and "mail.google.com/mail/?view=cm" in c[1] for c in self.os_calls)
        )

    def test_run_command_executes_safe_shell_command_and_blocks_destructive_patterns(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            macos_integrations=False,
            suppress_os_notifications=True,
        )
        ok_res = executor.execute(
            RouteDecision(
                intent=IntentType.RUN_COMMAND,
                confidence=0.95,
                title="Echo greeting",
                command="echo hello-argon",
            ),
            source_app="ClipAgent",
        )
        self.assertTrue(ok_res.executed)
        self.assertEqual(ok_res.status, "executed_command")
        self.assertIn("hello-argon", ok_res.metadata["output"])

        blocked_res = executor.execute(
            RouteDecision(
                intent=IntentType.RUN_COMMAND,
                confidence=0.95,
                command="rm -rf /",
            ),
            source_app="ClipAgent",
        )
        self.assertFalse(blocked_res.executed)
        self.assertEqual(blocked_res.status, "blocked_unsafe_command")

        # Read-only commands (even with 2>/dev/null or 2>&1) should NOT require confirmation
        self.assertFalse(requires_shell_confirmation("ls -la ~/Downloads 2>/dev/null"))
        self.assertFalse(requires_shell_confirmation("mdfind -name pawan_cv 2>&1"))
        self.assertFalse(requires_shell_confirmation("git status && lsof -i :8080"))

        # Mutating / sensitive commands MUST require confirmation
        self.assertTrue(requires_shell_confirmation("rm ~/Downloads/temp.txt"))
        self.assertTrue(requires_shell_confirmation("mv a.pdf b.pdf"))
        self.assertTrue(requires_shell_confirmation("killall Safari"))
        self.assertTrue(requires_shell_confirmation("git push origin main"))
        self.assertTrue(requires_shell_confirmation("echo secret > ~/Desktop/out.txt"))

        paused_step = executor.execute_command_step(
            RouteDecision(
                intent=IntentType.RUN_COMMAND,
                confidence=0.95,
                title="Delete temp file",
                command="rm -f /tmp/tori-nonexistent-test.txt",
            ),
            source_app="Tori",
            notify=False,
            pause_on_sensitive=True,
        )
        self.assertFalse(paused_step.executed)
        self.assertTrue(paused_step.requires_approval)
        self.assertEqual(paused_step.status, "awaiting_command_approval")

    def test_dry_run_and_applescript_escaping(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            macos_integrations=True,
            dry_run=True,
        )
        res = executor.execute(
            RouteDecision(intent=IntentType.TODO_TASK, confidence=0.9, title="Test Task"),
            source_app="Slack",
        )
        self.assertFalse(res.executed)
        self.assertEqual(res.status, "dry_run")
        self.assertEqual(len(self.os_calls), 0)

        malicious = 'Hello "world" \\ do shell script "whoami"'
        self.assertEqual(
            escape_applescript_string(malicious),
            'Hello \\"world\\" \\\\ do shell script \\"whoami\\"',
        )


if __name__ == "__main__":
    unittest.main()
