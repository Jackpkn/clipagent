from pathlib import Path
import subprocess
import tempfile
import unittest

from clipagent.actions import ActionExecutor
from clipagent.gatekeeper import Gatekeeper
from clipagent.hud import default_hud_binary_path
from clipagent.integrations import build_github_issue_url, build_linear_issue_url
from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType, RouteDecision
from clipagent.router import RuleBasedRouterBackend


class V3ActionsAndHudTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.os_calls: list[list[str]] = []
        self.copied_texts: list[str] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_runner(self, cmd: list[str]) -> tuple[int, str]:
        self.os_calls.append(cmd)
        return (0, "ok")

    def test_chat_reply_copies_response_to_clipboard_and_marks_gatekeeper_self_write(self) -> None:
        gate = Gatekeeper()
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            clipboard_writer=lambda txt: self.copied_texts.append(txt),
            on_self_write=gate.mark_self_write,
            macos_integrations=True,
            dry_run=False,
        )
        decision = RouteDecision(
            intent=IntentType.CHAT_REPLY,
            confidence=0.91,
            reasoning="Slack ping needing quick reply",
            title="Reply to deployment check",
            summary="Hey are we good to ship v0.3?",
            body="Yes, tests are green — shipping v0.3 now!",
        )
        res = executor.execute(decision, source_app="Slack")
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "copied_chat_reply")
        self.assertEqual(self.copied_texts, ["Yes, tests are green — shipping v0.3 now!"])

        # Verify Gatekeeper suppresses ClipAgent's own clipboard write so it never infinite-loops!
        loop_snap = ClipboardSnapshot(
            change_count=99,
            text="Yes, tests are green — shipping v0.3 now!",
            frontmost_app="Slack",
        )
        verdict = gate.evaluate(loop_snap)
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.reason, "self_write")

    def test_stack_trace_routes_to_issue_ticket_and_opens_github_or_linear_after_approval(self) -> None:
        router = RuleBasedRouterBackend()
        trace = (
            "Traceback (most recent call last):\n"
            '  File "app.py", line 42, in login\n'
            "ValueError: invalid OAuth state token"
        )
        dec = router.classify(
            EnrichedEvent(snapshot=ClipboardSnapshot(change_count=4, text=trace, frontmost_app="Terminal"))
        )
        self.assertEqual(dec.intent, IntentType.ISSUE_TICKET)
        self.assertIn("ValueError", dec.title)

        gh_url = build_github_issue_url(repo="pawan/clipagent", title=dec.title, body=dec.body)
        self.assertIn("https://github.com/pawan/clipagent/issues/new?", gh_url)

        lin_url = build_linear_issue_url(team="ENG", title=dec.title, description=dec.body)
        self.assertIn("https://linear.app/ENG/issue/new?", lin_url)

        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=self._fake_runner,
            approval_prompt=lambda _d: "approve",
            issue_target="github",
            github_repo="pawan/clipagent",
            macos_integrations=True,
            dry_run=False,
        )
        res = executor.execute(dec, source_app="Terminal")
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "created_issue_ticket")
        self.assertTrue(
            any(c[0] == "/usr/bin/open" and "github.com/pawan/clipagent/issues/new" in c[1] for c in self.os_calls)
        )

    def test_compiled_swift_floating_hud_binary_passes_self_test(self) -> None:
        hud_bin = default_hud_binary_path()
        self.assertTrue(hud_bin.is_file(), f"Expected compiled HUD binary at {hud_bin}")
        proc = subprocess.run(
            [str(hud_bin), "--self-test"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("HUD_SELF_TEST_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
