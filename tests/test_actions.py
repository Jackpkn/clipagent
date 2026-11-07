import json
from pathlib import Path
import tempfile
import unittest

from clipagent.models import IntentType, RouteDecision
from clipagent.actions import ActionExecutor, escape_applescript_string


class ActionExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.os_calls: list[list[str]] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_runner(self, cmd: list[str]) -> tuple[int, str]:
        self.os_calls.append(cmd)
        return (0, "ok")

    def test_todo_task_auto_executes_and_persists_to_local_inbox_and_audit_log(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            macos_integrations=True,
            dry_run=False,
        )
        decision = RouteDecision(
            intent=IntentType.TODO_TASK,
            confidence=0.91,
            reasoning="Clear reminder",
            title="Renew staging SSL cert",
            summary="Renew staging SSL cert tomorrow morning",
            due_date="tomorrow",
        )
        res = executor.execute(decision, source_app="Slack")
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "created_todo")
        self.assertFalse(res.requires_approval)

        tasks_file = self.state_dir / "todos.jsonl"
        self.assertTrue(tasks_file.is_file())
        saved = json.loads(tasks_file.read_text(encoding="utf-8").strip())
        self.assertEqual(saved["title"], "Renew staging SSL cert")
        self.assertTrue(any("Reminders" in " ".join(call) for call in self.os_calls))

    def test_email_send_never_executes_without_explicit_human_approval(self) -> None:
        # 1. Human rejects in HUD -> zero external send commands run
        reject_executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            approval_prompt=lambda _dec: "cancel",
            macos_integrations=True,
            dry_run=False,
        )
        send_decision = RouteDecision(
            intent=IntentType.EMAIL_SEND,
            confidence=0.95,
            reasoning="Explicit send instruction",
            recipient="legal@acme.io",
            subject="Signed NDA",
            body="Hi team, attached is the signed NDA.",
        )
        rejected = reject_executor.execute(send_decision, source_app="Slack")
        self.assertFalse(rejected.executed)
        self.assertEqual(rejected.status, "cancelled_by_user")
        self.assertTrue(rejected.requires_approval)
        self.assertEqual(len(self.os_calls), 0)

        # 2. Human clicks "Save as Draft" in HUD -> downgrades safely to unsent draft
        draft_executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            approval_prompt=lambda _dec: "draft",
            macos_integrations=True,
            dry_run=False,
        )
        downgraded = draft_executor.execute(send_decision, source_app="Slack")
        self.assertTrue(downgraded.executed)
        self.assertEqual(downgraded.status, "staged_email_draft")
        mail_scripts = [" ".join(c) for c in self.os_calls if "Mail" in " ".join(c)]
        self.assertEqual(len(mail_scripts), 1)
        self.assertNotIn("send msg", mail_scripts[0])

    def test_dry_run_previews_action_without_running_os_commands(self) -> None:
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            macos_integrations=True,
            dry_run=True,
        )
        decision = RouteDecision(
            intent=IntentType.EMAIL_DRAFT,
            confidence=0.89,
            reasoning="Reply needed",
            recipient="rahul@acme.io",
            subject="Re: Q4 Deck",
            body="Hi Rahul, sending it shortly.",
        )
        res = executor.execute(decision, source_app="Slack")
        self.assertFalse(res.executed)
        self.assertEqual(res.status, "dry_run")
        self.assertEqual(len(self.os_calls), 0)

    def test_escapes_quotes_and_backslashes_against_applescript_injection(self) -> None:
        malicious = 'Hello "world" \\ do shell script "whoami"'
        escaped = escape_applescript_string(malicious)
        self.assertEqual(escaped, 'Hello \\"world\\" \\\\ do shell script \\"whoami\\"')


if __name__ == "__main__":
    unittest.main()

