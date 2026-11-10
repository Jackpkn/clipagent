import json
from pathlib import Path
import socket
import tempfile
import unittest

from clipagent.actions import ActionExecutor
from clipagent.cli import collect_doctor_report
from clipagent.clipboard import parse_probe_payload
from clipagent.companion_ipc import (
    CompanionIPCServer,
    format_done_event,
    list_pinned_items,
    load_recent_history,
    pin_history_item,
    run_inline_prompt,
    suggest_quick_actions,
    unpin_history_item,
)
from clipagent.context import ScreenpipeContextStitcher
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType, RouteDecision
from clipagent.router import (
    IntentRouter,
    ROUTER_SYSTEM_PROMPT,
    RuleBasedRouterBackend,
    format_router_prompt,
    parse_route_decision,
)
from clipagent.settings import load_user_settings, save_user_settings


class _StaticProbe:
    def __init__(self, snap: ClipboardSnapshot) -> None:
        self._snap = snap

    def read(self) -> ClipboardSnapshot:
        return self._snap


class V5FeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.png_path = self.state_dir / "sample.png"
        self.png_path.write_bytes(b"\x89PNG\r\n\x1a\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_inline_prompt_refines_previous_output_multi_turn(self) -> None:
        probe = _StaticProbe(ClipboardSnapshot(change_count=1, text="", frontmost_app="Slack"))
        gate = Gatekeeper()
        stitcher = ScreenpipeContextStitcher(state_dir=self.state_dir)
        router = IntentRouter(backend=RuleBasedRouterBackend())
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False)
        thinking_seen: list[str] = []

        original_draft = (
            "Hi team,\n\n"
            "I wanted to reach out and let everyone know that I am currently reviewing the pull request.\n"
            "I will share my detailed feedback later tonight.\n\n"
            "Best regards,"
        )
        res = run_inline_prompt(
            "Make it shorter",
            probe=probe,
            gatekeeper=gate,
            stitcher=stitcher,
            router=router,
            executor=executor,
            previous_output=original_draft,
            on_thinking=thinking_seen.append,
        )
        self.assertTrue(res["refined_from_previous"])
        self.assertEqual(thinking_seen[-1], "Refining response…")
        self.assertEqual(res["decision"]["intent"], "chat_reply")
        self.assertEqual(res["action"]["status"], "copied_chat_reply")
        refined_body = res["decision"]["body"]
        self.assertTrue(len(refined_body) > 0)
        self.assertLess(len(refined_body), len(original_draft))

    def test_suggest_quick_actions_adapts_to_screenshot_stacktrace_code_and_selection(self) -> None:
        img_chips = suggest_quick_actions("", has_image=True)
        img_labels = [c["label"] for c in img_chips]
        self.assertIn("Extract Text", img_labels)
        self.assertIn("Summarize", img_labels)

        trace_chips = suggest_quick_actions(
            "Traceback (most recent call last):\n  File 'app.py', line 9\nValueError: invalid token"
        )
        trace_labels = [c["label"] for c in trace_chips]
        self.assertIn("Explain Error", trace_labels)
        self.assertIn("Open Issue", trace_labels)

        code_chips = suggest_quick_actions("def calculate_total(items):\n    return sum(x.price for x in items)")
        code_labels = [c["label"] for c in code_chips]
        self.assertIn("Explain Code", code_labels)
        self.assertIn("Refactor", code_labels)

        chat_chips = suggest_quick_actions(
            "Hey can you review the Q4 launch doc before 4pm?",
            has_selection=True,
            source_app="Slack",
        )
        chat_labels = [c["label"] for c in chat_chips]
        self.assertIn("Draft Reply", chat_labels)
        self.assertIn("Make Shorter", chat_labels)

    def test_vision_ocr_on_screenshot_blocks_secrets_in_gatekeeper_and_routes_offline(self) -> None:
        raw_json = json.dumps(
            {
                "change_count": 7,
                "text": "",
                "types": ["public.png"],
                "frontmost_app": "Preview",
                "image_path": str(self.png_path),
                "image_mime_type": "image/png",
                "ocr_text": "Team Sync Meeting tomorrow at 3pm on Zoom",
            }
        )
        snap = parse_probe_payload(raw_json)
        self.assertEqual(snap.ocr_text, "Team Sync Meeting tomorrow at 3pm on Zoom")

        # 1. Gatekeeper blocks screenshots whose OCR text contains a secret key or OTP
        gate = Gatekeeper()
        secret_img_snap = ClipboardSnapshot(
            change_count=8,
            text="",
            types=("public.png",),
            frontmost_app="Preview",
            image_path=str(self.png_path),
            image_mime_type="image/png",
            ocr_text="OPENAI_API_KEY=sk-proj-1234567890abcdefghijklmnop",
        )
        verdict = gate.evaluate(secret_img_snap)
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.reason, "secret_detected")

        # 2. Safe screenshot with OCR text passes Gatekeeper and routes offline via RuleBasedRouterBackend
        safe_verdict = gate.evaluate(snap)
        self.assertTrue(safe_verdict.allowed)

        enriched = EnrichedEvent(snapshot=snap, trigger_mode="image_copy")
        prompt_str = format_router_prompt(enriched)
        self.assertIn("Screenshot OCR Text:", prompt_str)
        self.assertIn("Team Sync Meeting tomorrow at 3pm on Zoom", prompt_str)

        rule_router = RuleBasedRouterBackend()
        cal_decision = rule_router.classify(enriched)
        self.assertEqual(cal_decision.intent, IntentType.CALENDAR_EVENT)

        crash_img_snap = ClipboardSnapshot(
            change_count=9,
            text="",
            types=("public.png",),
            frontmost_app="iTerm2",
            image_path=str(self.png_path),
            image_mime_type="image/png",
            ocr_text="Traceback (most recent call last):\nKeyError: 'session_id'",
        )
        crash_decision = rule_router.classify(EnrichedEvent(snapshot=crash_img_snap, trigger_mode="image_copy"))
        self.assertEqual(crash_decision.intent, IntentType.ISSUE_TICKET)

    def test_inline_prompt_supports_voice_command_mode(self) -> None:
        probe = _StaticProbe(
            ClipboardSnapshot(
                change_count=3,
                text="Hey are you free for a quick sync tomorrow?",
                frontmost_app="Slack",
            )
        )
        gate = Gatekeeper()
        stitcher = ScreenpipeContextStitcher(state_dir=self.state_dir)
        router = IntentRouter(backend=RuleBasedRouterBackend())
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False)
        thinking_seen: list[str] = []

        res = run_inline_prompt(
            "Remind me to reply to Alex before 5pm",
            probe=probe,
            gatekeeper=gate,
            stitcher=stitcher,
            router=router,
            executor=executor,
            is_voice=True,
            on_thinking=thinking_seen.append,
        )
        self.assertTrue(res["voice_command"])
        self.assertEqual(thinking_seen[-1], "Processing voice command…")
        self.assertEqual(res["decision"]["intent"], "todo_task")

    def test_history_drawer_supports_search_filtering_and_pinning(self) -> None:
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False)
        executor.execute(
            RouteDecision(
                intent=IntentType.CHAT_REPLY,
                confidence=0.95,
                reasoning="reply 1",
                title="Postgres Pool Fix",
                body="Increase max_connections in postgresql.conf to 200.",
            ),
            source_app="Slack",
        )
        executor.execute(
            RouteDecision(
                intent=IntentType.TODO_TASK,
                confidence=0.92,
                reasoning="todo 1",
                title="Book flight to Tokyo",
                summary="Book ANA flight for conference",
            ),
            source_app="Chrome",
        )

        all_items = load_recent_history(self.state_dir, limit=10)
        self.assertEqual(len(all_items), 2)

        # Search filtering
        pg_only = load_recent_history(self.state_dir, limit=10, query="postgresql")
        self.assertEqual(len(pg_only), 1)
        self.assertEqual(pg_only[0]["title"], "Postgres Pool Fix")

        # Pinning an older item moves it to the top and marks pinned=True
        older_item = all_items[1]
        pin_history_item(self.state_dir, older_item)
        self.assertEqual(len(list_pinned_items(self.state_dir)), 1)

        with_pins = load_recent_history(self.state_dir, limit=10)
        self.assertTrue(with_pins[0]["pinned"])
        self.assertEqual(with_pins[0]["id"], older_item["id"])

        # Unpinning restores normal order
        unpin_history_item(self.state_dir, older_item["id"])
        self.assertEqual(len(list_pinned_items(self.state_dir)), 0)
        after_unpin = load_recent_history(self.state_dir, limit=10)
        self.assertFalse(after_unpin[0].get("pinned", False))

    def test_richer_note_targets_support_apple_notes_and_obsidian_vault(self) -> None:
        vault_dir = self.state_dir / "obsidian_vault"
        saved_cfg = save_user_settings(
            self.state_dir,
            note_target="obsidian",
            obsidian_vault=str(vault_dir),
        )
        self.assertEqual(saved_cfg["note_target"], "obsidian")
        self.assertEqual(load_user_settings(self.state_dir)["obsidian_vault"], str(vault_dir))

        os_calls: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> tuple[int, str]:
            os_calls.append(cmd)
            return (0, "ok")

        # 1. Obsidian target writes markdown file in vault
        obs_executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=fake_runner,
            note_target="obsidian",
            obsidian_vault=str(vault_dir),
            macos_integrations=True,
            dry_run=False,
        )
        note_dec = RouteDecision(
            intent=IntentType.NOTE,
            confidence=0.90,
            reasoning="Architecture note",
            title="Vector Index Benchmark",
            body="HNSW recall reached 0.98 at ef_search=64.",
        )
        obs_res = obs_executor.execute(note_dec, source_app="Cursor")
        self.assertTrue(obs_res.executed)
        self.assertEqual(obs_res.status, "saved_note")
        vault_files = list(vault_dir.glob("*.md"))
        self.assertEqual(len(vault_files), 1)
        self.assertIn("HNSW recall reached 0.98", vault_files[0].read_text(encoding="utf-8"))

        # 2. Apple Notes target invokes Notes.app via AppleScript
        apple_notes_executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=fake_runner,
            note_target="apple-notes",
            macos_integrations=True,
            dry_run=False,
        )
        an_res = apple_notes_executor.execute(note_dec, source_app="Safari")
        self.assertTrue(an_res.executed)
        self.assertTrue(any('tell application "Notes"' in " ".join(c) for c in os_calls))

        doc_report = collect_doctor_report(self.state_dir)
        self.assertEqual(doc_report["note_target"], "obsidian")
        self.assertEqual(doc_report["obsidian_vault"], str(vault_dir))

    def test_ipc_server_replays_cached_history_and_inline_prompt_clears_stale_ocr_on_dropped_image(self) -> None:
        srv = CompanionIPCServer(self.state_dir / "test.sock")
        srv.broadcast({"type": "status", "paused": False})
        srv.broadcast(
            {
                "type": "history_list",
                "items": [{"id": "pin-1", "title": "Pinned Item", "body": "Saved text", "pinned": True}],
            }
        )
        s_srv, s_cli = socket.socketpair()
        try:
            srv.attach_socket(s_srv)
            s_cli.settimeout(1.0)
            received = s_cli.recv(4096).decode("utf-8").splitlines()
            events = [json.loads(line) for line in received if line.strip()]
            event_types = [e["type"] for e in events]
            self.assertIn("status", event_types)
            self.assertIn("history_list", event_types)
        finally:
            s_cli.close()
            srv.close()

        dropped_img = self.state_dir / "dropped.png"
        dropped_img.write_bytes(b"\x89PNG\r\n\x1a\n")
        stale_clip_probe = _StaticProbe(
            ClipboardSnapshot(
                change_count=10,
                text="",
                types=("public.png",),
                frontmost_app="Finder",
                image_path=str(self.png_path),
                image_mime_type="image/png",
                ocr_text="Team Sync Meeting tomorrow at 3pm on Zoom",
            )
        )
        seen_ocr: list[str] = []

        class _InspectingRouter:
            name = "inspect"

            def classify(self, event: EnrichedEvent) -> RouteDecision:
                seen_ocr.append(event.snapshot.ocr_text)
                return RouteDecision(
                    intent=IntentType.CHAT_REPLY,
                    confidence=0.95,
                    reasoning="inspected dropped image",
                    title="Dropped Image Summary",
                    body="Inspected dropped image cleanly.",
                )

        run_inline_prompt(
            "Summarize this dropped image",
            probe=stale_clip_probe,
            gatekeeper=Gatekeeper(),
            stitcher=ScreenpipeContextStitcher(state_dir=self.state_dir),
            router=IntentRouter(backend=_InspectingRouter()),
            executor=ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False),
            dropped_image_path=str(dropped_img),
            dropped_label="dropped.png",
        )
        self.assertEqual(seen_ocr, [""])

    def test_gemini_4_argon_unrestricted_prompt_and_command_execution(self) -> None:
        self.assertIn("run_command", ROUTER_SYSTEM_PROMPT)
        self.assertIn('"command"', ROUTER_SYSTEM_PROMPT)
        self.assertNotIn('Prefer "ignore" for normal code functions', ROUTER_SYSTEM_PROMPT)

        raw = json.dumps(
            {
                "intent": "run_command",
                "confidence": 0.98,
                "reasoning": "User wants to check listening ports and disk usage.",
                "title": "Check Disk & Ports",
                "command": "df -h / && lsof -i :8080",
                "body": "",
            }
        )
        decision = parse_route_decision(raw)
        self.assertEqual(decision.intent, IntentType.RUN_COMMAND)
        self.assertEqual(decision.command, "df -h / && lsof -i :8080")

        ran_cmds: list[list[str]] = []

        def fake_cmd_runner(cmd: list[str]) -> tuple[int, str]:
            ran_cmds.append(cmd)
            return (0, "Filesystem Size Used Avail Capacity\n/dev/disk3s1 460Gi 210Gi 250Gi 46%")

        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=fake_cmd_runner,
            macos_integrations=False,
            dry_run=False,
        )
        res = executor.execute(decision, source_app="Terminal")
        self.assertTrue(res.executed)
        self.assertEqual(res.status, "executed_command")
        self.assertEqual(ran_cmds, [["/bin/zsh", "-lc", "df -h / && lsof -i :8080"]])
        self.assertIn("460Gi", res.metadata["output"])

        done_ev = format_done_event(decision, res)
        self.assertEqual(done_ev["status"], "executed_command")
        self.assertEqual(done_ev["title"], "Check Disk & Ports")
        self.assertIn("460Gi", done_ev["body"])


if __name__ == "__main__":
    unittest.main()

