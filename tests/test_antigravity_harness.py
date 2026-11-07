import asyncio
import unittest

from clipagent.clipboard import ClipboardTracker
from clipagent.context import ScreenpipeContextStitcher
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot
from clipagent.antigravity_harness import (
    build_harness_blueprint,
    dispatch_clipboard_poll_to_agent,
    validate_antigravity_readiness,
)


class _ListProbe:
    def __init__(self, items: list[ClipboardSnapshot]) -> None:
        self._items = items
        self._i = 0

    def read(self) -> ClipboardSnapshot:
        val = self._items[self._i]
        if self._i < len(self._items) - 1:
            self._i += 1
        return val


class AntigravityHarnessTests(unittest.TestCase):
    def test_trigger_only_wakes_agent_when_gatekeeper_allows_copy(self) -> None:
        probe = _ListProbe(
            [
                ClipboardSnapshot(change_count=1, text="baseline", timestamp=1.0),
                # Secret copy -> MUST NOT reach ctx.send
                ClipboardSnapshot(
                    change_count=2,
                    text="sk-proj-1234567890abcdefghijklmnopqrstuvwx",
                    frontmost_app="Slack",
                    timestamp=2.0,
                ),
                # Actionable copy -> reaches ctx.send with stitched Screenpipe context
                ClipboardSnapshot(
                    change_count=3,
                    text="Please send Rahul the updated SOC2 report before 6pm",
                    frontmost_app="Slack",
                    timestamp=3.0,
                ),
            ]
        )
        tracker = ClipboardTracker(probe=probe)
        gatekeeper = Gatekeeper()
        stitcher = ScreenpipeContextStitcher(
            fetcher=lambda _n: {
                "data": [
                    {
                        "content": {
                            "app_name": "Slack",
                            "window_name": "DM — rahul@acme.io",
                            "text": "Rahul Verma <rahul@acme.io>",
                        }
                    }
                ]
            }
        )
        sent_messages: list[str] = []

        async def fake_send(msg: str) -> None:
            sent_messages.append(msg)

        async def run_steps() -> None:
            await dispatch_clipboard_poll_to_agent(fake_send, tracker, gatekeeper, stitcher)  # baseline
            await dispatch_clipboard_poll_to_agent(fake_send, tracker, gatekeeper, stitcher)  # secret dropped
            await dispatch_clipboard_poll_to_agent(fake_send, tracker, gatekeeper, stitcher)  # allowed

        asyncio.run(run_steps())
        self.assertEqual(len(sent_messages), 1)
        self.assertNotIn("sk-proj-", sent_messages[0])
        self.assertIn("rahul@acme.io", sent_messages[0])
        self.assertIn("SOC2 report", sent_messages[0])

    def test_blueprint_enforces_deny_by_default_and_human_gate_for_send_email(self) -> None:
        bp = build_harness_blueprint(
            mode="ollama",
            ollama_model="gemma4:26b",
            enable_screenpipe_mcp=True,
            todoist_token="test-token-123",
        )
        self.assertEqual(bp["mode"], "ollama")
        self.assertEqual(bp["default_policy"], "deny_all")
        self.assertIn("stage_email_draft", bp["auto_allowed_tools"])
        self.assertIn("create_todo_task", bp["auto_allowed_tools"])
        self.assertIn("send_email_approved", bp["ask_user_tools"])
        self.assertNotIn("send_email_approved", bp["auto_allowed_tools"])
        server_names = [s["name"] for s in bp["mcp_servers"]]
        self.assertIn("screenpipe", server_names)
        self.assertIn("todoist", server_names)

    def test_readiness_check_guides_gemini_api_key_and_allows_keyless_local_modes(self) -> None:
        ok_gemini, msg_gemini = validate_antigravity_readiness(mode="gemini", env={})
        self.assertFalse(ok_gemini)
        self.assertIn("https://aistudio.google.com/app/api-keys", msg_gemini)

        ok_ollama, _ = validate_antigravity_readiness(mode="ollama", env={})
        # Even without GEMINI_API_KEY, ollama mode never complains about cloud API keys
        self.assertNotIn("GEMINI_API_KEY", _)
        _ = ok_ollama

        bp_vertex = build_harness_blueprint(
            mode="vertex",
            vertex_project="aisre-509712",
            vertex_location="global",
            model="gemini-4-argon",
        )
        self.assertEqual(bp_vertex["mode"], "vertex")
        self.assertEqual(bp_vertex["model"], "gemini-4-argon")
        self.assertEqual(bp_vertex["vertex_project"], "aisre-509712")


if __name__ == "__main__":
    unittest.main()

