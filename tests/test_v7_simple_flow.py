import io
import json
from pathlib import Path
import tempfile
import unittest
import unittest.mock
import urllib.error

from clipagent.actions import ActionExecutor
from clipagent.cli import build_parser
from clipagent.companion_ipc import build_copy_nudge_event, format_done_event, run_inline_prompt
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType
from clipagent.router import (
    IntentRouter,
    RuleBasedRouterBackend,
    VertexRouterBackend,
    extract_candidate_json_text,
    parse_route_decision,
)


class _StubProbe:
    def __init__(self, snap: ClipboardSnapshot) -> None:
        self._snap = snap

    def read(self) -> ClipboardSnapshot:
        return self._snap


class SimpleZeroBurdenFlowTests(unittest.TestCase):
    def test_copy_then_say_explain_returns_answer_without_overwriting_clipboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            copied_writes: list[str] = []
            os_calls: list[list[str]] = []

            probe = _StubProbe(
                ClipboardSnapshot(
                    change_count=5,
                    text="SELECT user_id, COUNT(*) FROM orders GROUP BY user_id HAVING COUNT(*) > 10;",
                    types=("public.utf8-plain-text",),
                    frontmost_app="TablePlus",
                )
            )
            executor = ActionExecutor(
                state_dir=state_dir,
                command_runner=lambda cmd: (os_calls.append(cmd) or 0, ""),
                clipboard_writer=copied_writes.append,
                macos_integrations=True,
                suppress_os_notifications=True,
            )
            router = IntentRouter(backend=RuleBasedRouterBackend())
            done_events: list[dict] = []

            res = run_inline_prompt(
                "explain",
                probe=probe,
                gatekeeper=Gatekeeper(),
                router=router,
                executor=executor,
                on_result=lambda dec, act: done_events.append(format_done_event(dec, act)),
                state_dir=state_dir,
            )

            self.assertEqual(res["decision"]["intent"], "answer")
            self.assertEqual(res["action"]["status"], "answered")
            self.assertEqual(copied_writes, [])
            self.assertFalse(any("display notification" in " ".join(c) for c in os_calls))
            self.assertEqual(len(done_events), 1)
            self.assertIn("SELECT user_id", done_events[0]["body"])

    def test_copy_then_say_remind_me_automatically_creates_timed_reminder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            os_calls: list[list[str]] = []

            probe = _StubProbe(
                ClipboardSnapshot(
                    change_count=8,
                    text="Pay AWS invoice $420 before tomorrow 5pm",
                    types=("public.utf8-plain-text",),
                    frontmost_app="Slack",
                )
            )
            executor = ActionExecutor(
                state_dir=state_dir,
                command_runner=lambda cmd: (os_calls.append(cmd) or 0, ""),
                macos_integrations=True,
                suppress_os_notifications=True,
            )
            router = IntentRouter(backend=RuleBasedRouterBackend())

            res = run_inline_prompt(
                "remind me",
                probe=probe,
                gatekeeper=Gatekeeper(),
                router=router,
                executor=executor,
                state_dir=state_dir,
            )

            self.assertEqual(res["decision"]["intent"], "todo_task")
            self.assertEqual(res["action"]["status"], "created_todo")
            self.assertIn("Pay AWS invoice", res["decision"]["title"])
            reminder_scripts = [c[-1] for c in os_calls if c and c[0] == "/usr/bin/osascript"]
            self.assertEqual(len(reminder_scripts), 1)
            self.assertIn('tell application "Reminders"', reminder_scripts[0])
            self.assertIn("remind me date", reminder_scripts[0])

    def test_vertex_enables_google_search_on_inline_queries_and_falls_back_cleanly_on_400(self) -> None:
        vb = VertexRouterBackend(api_key="AQ.fake-key", max_retries=0)
        inline_event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=1,
                text="User instruction: what is the latest Go release version?\n\n[Available Clipboard Context — use ONLY if relevant, ignore if unrelated]:\nbuy groceries",
                frontmost_app="Arc",
            ),
            trigger_mode="inline_prompt",
        )
        body_dict = json.loads(vb._build_event_request_body(inline_event, enable_google_search=True).decode("utf-8"))
        self.assertIn("tools", body_dict)
        self.assertEqual(body_dict["tools"], [{"googleSearch": {}}])
        self.assertNotIn("responseMimeType", body_dict["generationConfig"])

        api_resp = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": 'Here is the result:\n```json\n{"intent":"answer","confidence":0.96,"title":"Latest Go Release","body":"Go 1.24 is the current release."}\n```'
                            }
                        ]
                    },
                    "groundingMetadata": {
                        "groundingChunks": [
                            {"web": {"title": "go.dev", "uri": "https://go.dev/doc/devel/release"}}
                        ]
                    },
                }
            ]
        }
        extracted = extract_candidate_json_text(api_resp)
        dec = parse_route_decision(extracted)
        self.assertEqual(dec.intent, IntentType.ANSWER)
        self.assertIn("Go 1.24", dec.body)
        self.assertIn("go.dev", dec.body)

        sent_payloads: list[dict] = []

        def _fake_express(raw_bytes: bytes) -> str:
            parsed = json.loads(raw_bytes.decode("utf-8"))
            sent_payloads.append(parsed)
            if "tools" in parsed:
                raise urllib.error.HTTPError(
                    url="https://aiplatform.googleapis.com",
                    code=400,
                    msg="Bad Request",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=io.BytesIO(b"googleSearch unsupported"),
                )
            return '{"intent":"answer","confidence":0.94,"title":"Fallback Answer","body":"Answered cleanly."}'

        vb._call_express_endpoint = _fake_express  # type: ignore[method-assign]
        with unittest.mock.patch("clipagent.router.has_vertex_adc_file", return_value=False):
            routed = vb.classify(inline_event)
        self.assertEqual(len(sent_payloads), 2)
        self.assertIn("tools", sent_payloads[0])
        self.assertNotIn("tools", sent_payloads[1])
        self.assertEqual(routed.intent, IntentType.ANSWER)
        self.assertEqual(routed.body, "Answered cleanly.")

    def test_watch_flags_and_short_copy_nudge(self) -> None:
        parser = build_parser()
        self.assertTrue(parser.parse_args(["watch", "--ask-first"]).ask_first)
        self.assertTrue(parser.parse_args(["watch", "--on-demand"]).on_demand)

        gate = Gatekeeper()
        short_term_snap = ClipboardSnapshot(
            change_count=99,
            text="Kubernetes",
            types=("public.utf8-plain-text",),
            frontmost_app="Google Chrome",
            timestamp=2000.0,
        )
        nudge = build_copy_nudge_event(short_term_snap, gatekeeper=gate)
        self.assertIsNotNone(nudge)
        assert nudge is not None
        self.assertEqual(nudge["subtitle"], "Kubernetes")
        self.assertEqual(nudge["micro_actions"], [])


if __name__ == "__main__":
    unittest.main()
