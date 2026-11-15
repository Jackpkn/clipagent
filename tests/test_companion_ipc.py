from __future__ import annotations

import json
from pathlib import Path
import socket
import time
from typing import Any
import unittest
import uuid

from clipagent.actions import ActionExecutor
from clipagent.companion_ipc import (
    CompanionIPCServer,
    ConversationMemory,
    PendingCommandSession,
    build_copy_nudge_event,
    execute_agentic_route,
    format_done_event,
    resume_pending_command,
    run_inline_prompt,
)
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType, RouteDecision
from clipagent.router import IntentRouter, RuleBasedRouterBackend, VertexRouterBackend


class _StaticProbe:
    def __init__(self, snap: ClipboardSnapshot) -> None:
        self._snap = snap

    def read(self) -> ClipboardSnapshot:
        return self._snap


class _FakeMemoryClient:
    def __init__(
        self,
        *,
        context_return: str | None = "Confirmed Facts:\n- German visa appointment booked for July 15",
        raise_on_retrieve: Exception | None = None,
        raise_on_record: Exception | None = None,
    ) -> None:
        self.context_return = context_return
        self.raise_on_retrieve = raise_on_retrieve
        self.raise_on_record = raise_on_record
        self.retrieve_calls: list[dict[str, Any]] = []
        self.record_calls: list[dict[str, Any]] = []

    def retrieve_context(
        self,
        query: str,
        *,
        max_privacy_tier: str = "local_only",
        token_budget: int = 1200,
    ) -> str | None:
        self.retrieve_calls.append({
            "query": query,
            "max_privacy_tier": max_privacy_tier,
            "token_budget": token_budget,
        })
        if self.raise_on_retrieve is not None:
            raise self.raise_on_retrieve
        return self.context_return

    def record_event_async(
        self,
        source: str,
        event_type: str,
        title: str,
        content_text: str,
        domain_or_app: str = "tori",
        raw_payload: dict[str, Any] | None = None,
        privacy_tier: str = "local_only",
    ) -> None:
        if self.raise_on_record is not None:
            raise self.raise_on_record
        self.record_calls.append({
            "source": source,
            "event_type": event_type,
            "title": title,
            "content_text": content_text,
            "domain_or_app": domain_or_app,
            "raw_payload": dict(raw_payload or {}),
            "privacy_tier": privacy_tier,
        })


def _open_ipc_client(server: CompanionIPCServer, sock_path: Path) -> socket.socket:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.connect(str(sock_path))
        return client
    except PermissionError:
        client.close()
        srv_end, cli_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        server.attach_socket(srv_end)
        return cli_end


class CompanionIPCTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sock_path = Path(f"/tmp/ca-ipc-{uuid.uuid4().hex[:10]}.sock")
        self.state_dir = Path(f"/tmp/ca-state-{uuid.uuid4().hex[:10]}")
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.sock_path.unlink(missing_ok=True)
        for f in self.state_dir.glob("*"):
            f.unlink(missing_ok=True)
        if self.state_dir.exists():
            self.state_dir.rmdir()

    def test_ipc_server_recovers_stale_socket_and_roundtrips_status_and_commands(self) -> None:
        self.sock_path.write_text("stale", encoding="utf-8")
        received_cmds: list[dict[str, object]] = []
        server = CompanionIPCServer(
            self.sock_path,
            on_command=received_cmds.append,
        )
        server.start()
        try:
            server.broadcast({"type": "status", "paused": False, "muted_apps": ["Discord"]})
            with _open_ipc_client(server, self.sock_path) as client:
                with client.makefile("r", encoding="utf-8") as client_file:
                    initial_status = json.loads(client_file.readline())
                    self.assertEqual(initial_status["type"], "status")
                    self.assertEqual(initial_status["muted_apps"], ["Discord"])

                    client.sendall(
                        (json.dumps({"type": "prompt_submit", "instruction": "Remind me to ship v1"}) + "\n").encode(
                            "utf-8"
                        )
                    )
                    deadline = time.time() + 1.0
                    while not received_cmds and time.time() < deadline:
                        time.sleep(0.02)
                    self.assertEqual(len(received_cmds), 1)
                    self.assertEqual(received_cmds[0]["instruction"], "Remind me to ship v1")
        finally:
            server.close()

    def test_build_copy_nudge_event_is_predictable_and_respects_muted_apps(self) -> None:
        gate = Gatekeeper(custom_ignored_apps=["Telegram"])
        blocked = build_copy_nudge_event(
            ClipboardSnapshot(change_count=1, text="hello", frontmost_app="Telegram"),
            gatekeeper=gate,
        )
        self.assertIsNone(blocked)

        nudge = build_copy_nudge_event(
            ClipboardSnapshot(change_count=2, text="Kubernetes pod lifecycle", frontmost_app="Chrome"),
            gatekeeper=gate,
        )
        self.assertIsNotNone(nudge)
        assert nudge is not None
        self.assertEqual(nudge["title"], "Copied in Chrome")
        self.assertEqual(nudge["subtitle"], "Kubernetes pod lifecycle")
        self.assertTrue(nudge["can_mute_app"])
        self.assertEqual(nudge["micro_actions"], [])

        # Re-copying the exact same text on a new Cmd+C (change_count=3) MUST still surface the Ask bar!
        nudge_repeat = build_copy_nudge_event(
            ClipboardSnapshot(change_count=3, text="Kubernetes pod lifecycle", frontmost_app="Chrome"),
            gatekeeper=gate,
        )
        self.assertIsNotNone(nudge_repeat)

        # Copying from Tori's own Reader Window (app="Tori" or app.tori.self-copy marker) never triggers a prompt
        self.assertIsNone(
            build_copy_nudge_event(
                ClipboardSnapshot(change_count=4, text="let x = 1", frontmost_app="Tori"),
                gatekeeper=gate,
            )
        )
        self.assertIsNone(
            build_copy_nudge_event(
                ClipboardSnapshot(
                    change_count=5,
                    text="let x = 1",
                    types=("public.utf8-plain-text", "app.tori.self-copy"),
                    frontmost_app="Chrome",
                ),
                gatekeeper=gate,
            )
        )

    def test_inline_prompt_withholds_password_manager_clipboard_and_supports_screen_and_refinement(self) -> None:
        gate = Gatekeeper()
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False)

        seen_texts: list[str] = []
        seen_modes: list[str] = []
        seen_images: list[str] = []

        class _SpyRouter:
            name = "spy"

            def classify(self, event):
                seen_texts.append(event.snapshot.text)
                seen_modes.append(event.trigger_mode)
                seen_images.append(event.snapshot.image_path)
                return RouteDecision(
                    intent=IntentType.ANSWER,
                    confidence=0.95,
                    title="Result",
                    body="Clean explanation output.",
                )

        router = IntentRouter(backend=_SpyRouter())

        # 1. Concealed password manager clipboard must NEVER be sent in inline prompt
        pw_probe = _StaticProbe(
            ClipboardSnapshot(
                change_count=2,
                text="super-secret-vault-password",
                types=("public.utf8-plain-text", "org.nspasteboard.ConcealedType"),
                frontmost_app="1Password",
            )
        )
        run_inline_prompt(
            "Remind me to rotate deployment keys tomorrow",
            probe=pw_probe,
            gatekeeper=gate,
            router=router,
            executor=executor,
        )
        self.assertNotIn("super-secret-vault-password", seen_texts[-1])

        # 2. Screen look + voice flag
        fake_screen_png = self.state_dir / "fake_screen.png"
        fake_screen_png.write_bytes(b"\x89PNG\r\n\x1a\n")
        thinking_msgs: list[str] = []
        done_events: list[dict[str, object]] = []
        run_inline_prompt(
            "What is on my screen right now?",
            probe=_StaticProbe(ClipboardSnapshot(change_count=3, text="", frontmost_app="Finder")),
            gatekeeper=gate,
            router=router,
            executor=executor,
            is_voice=True,
            screen_capturer=lambda: str(fake_screen_png),
            on_thinking=thinking_msgs.append,
            on_result=lambda d, a: done_events.append(format_done_event(d, a)),
        )
        self.assertEqual(seen_images[-1], str(fake_screen_png))
        self.assertEqual(seen_modes[-1], "voice_prompt")
        self.assertEqual(thinking_msgs[-1], "Looking at your screen…")
        self.assertEqual(done_events[-1]["body"], "Clean explanation output.")

        # 3. Multi-turn follow-up refinement
        run_inline_prompt(
            "Make it 3 bullet points",
            probe=_StaticProbe(ClipboardSnapshot(change_count=4, text="unrelated clip", frontmost_app="Chrome")),
            gatekeeper=gate,
            router=router,
            executor=executor,
            previous_output="Clean explanation output.",
        )
        self.assertIn("Previous Tori output to refine:", seen_texts[-1])
        self.assertNotIn("unrelated clip", seen_texts[-1])

    def test_followup_gmail_lets_gemini_pick_any_arbitrary_filename_semantically(self) -> None:
        import json as _json
        import tempfile

        from clipagent.models import EnrichedEvent
        from clipagent.router import GeminiRouterBackend, format_router_prompt

        with tempfile.TemporaryDirectory() as tmp_docs:
            fake_docs = Path(tmp_docs)
            # Notice: filename does NOT contain "cv" or "resume" — Gemini sees Available Local Files and picks it!
            arbitrary_file = fake_docs / "Pawan_Kumar_2026_Final.pdf"
            arbitrary_file.write_bytes(b"%PDF-1.4")

            # Verify format_router_prompt surfaces Available Local Files for inline/voice prompts
            sample_prompt = format_router_prompt(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=1, text="User instruction: email this", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                ),
                local_files=[arbitrary_file],
            )
            self.assertIn("Available Local Files", sample_prompt)
            self.assertIn(str(arbitrary_file), sample_prompt)

            def _fake_gemini_transport(_prompt: str) -> str:
                return _json.dumps(
                    {
                        "intent": "gmail_compose",
                        "confidence": 0.97,
                        "reasoning": "User wants to email Chris on Gmail and attach their profile PDF.",
                        "title": "Forward Deployed AI Engineer (#C3) — Pawan Kumar",
                        "summary": "Email draft to Chris with attached profile",
                        "body": "Hey Chris,\n\nI've attached my profile for the Forward Deployed AI Engineer role.",
                        "recipient": "chris.d@iserveworld.com",
                        "attachment_path": str(arbitrary_file),
                    }
                )

            os_calls: list[list[str]] = []
            executor = ActionExecutor(
                state_dir=self.state_dir,
                command_runner=lambda cmd: (os_calls.append(cmd) or 0, ""),
                attachment_search_dirs=[fake_docs],
                macos_integrations=True,
                suppress_os_notifications=True,
            )
            router = IntentRouter(backend=GeminiRouterBackend(api_key="fake", transport=_fake_gemini_transport))
            done_events: list[dict[str, object]] = []
            run_inline_prompt(
                "gamila dn shouldable to find the my cv and sent eh emai",
                probe=_StaticProbe(ClipboardSnapshot(change_count=5, text="", frontmost_app="Tori")),
                gatekeeper=Gatekeeper(),
                router=router,
                executor=executor,
                previous_output="Hey Chris,\n\nLet's chat at chris.d@iserveworld.com.",
                on_result=lambda d, a: done_events.append(format_done_event(d, a)),
            )
            self.assertEqual(len(done_events), 1)
            ev = done_events[0]
            self.assertEqual(ev["status"], "opened_gmail_compose")
            self.assertEqual(ev["title"], "Gmail Opened · Pawan_Kumar_2026_Final.pdf")
            self.assertIn("chris.d@iserveworld.com", str(ev["subtitle"]))
            self.assertIn("Revealed Pawan_Kumar_2026_Final.pdf in Finder", str(ev["subtitle"]))
            self.assertIn(["/usr/bin/open", "-R", str(arbitrary_file.resolve())], os_calls)
            self.assertTrue(any("mail.google.com/mail/?view=cm" in c[1] for c in os_calls if len(c) > 1))

    def test_agentic_run_command_feeds_return_back_to_gemini_and_explains_output(self) -> None:
        import json as _json

        from clipagent.router import GeminiRouterBackend

        prompts_seen: list[str] = []

        def _agentic_gemini_transport(prompt: str) -> str:
            prompts_seen.append(prompt)
            if "[Command Execution Observation #1]" not in prompt:
                return _json.dumps(
                    {
                        "intent": "run_command",
                        "confidence": 0.96,
                        "reasoning": "Check Desktop first for pawan_cv.",
                        "title": "Check Desktop for pawan_cv",
                        "command": "ls ~/Desktop/pawan_cv*",
                    }
                )
            return _json.dumps(
                {
                    "intent": "answer",
                    "confidence": 0.98,
                    "reasoning": "Inspected command output and found no pawan_cv on Desktop, explaining what returned.",
                    "title": "Desktop Check Result",
                    "summary": "No pawan_cv on Desktop; found Pawan_Kumar_Resume.pdf in Downloads.",
                    "body": "The command returned `zsh: no matches found: ~/Desktop/pawan_cv*` (exit 1) — there is no `pawan_cv` on your Desktop.\n\nYour resume is in Downloads at `/Users/pawankumar/Downloads/Pawan_Kumar_Resume.pdf`.",
                }
            )

        ran_cmds: list[list[str]] = []
        executor = ActionExecutor(
            state_dir=self.state_dir,
            command_runner=lambda cmd: (
                ran_cmds.append(cmd) or 1,
                "zsh: no matches found: /Users/pawankumar/Desktop/pawan_cv*",
            ),
            macos_integrations=False,
            suppress_os_notifications=True,
        )
        router = IntentRouter(backend=GeminiRouterBackend(api_key="fake", transport=_agentic_gemini_transport))
        done_events: list[dict[str, object]] = []

        res = run_inline_prompt(
            "find pawan_cv on desktop",
            probe=_StaticProbe(ClipboardSnapshot(change_count=9, text="", frontmost_app="ChatGPT")),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            on_result=lambda d, a: done_events.append(format_done_event(d, a)),
        )

        self.assertEqual(len(ran_cmds), 1)
        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("[Command Execution Observation #1]", prompts_seen[1])
        self.assertIn("Exit Code: 1", prompts_seen[1])
        self.assertIn("no matches found", prompts_seen[1])
        self.assertEqual(res["decision"]["intent"], "answer")
        self.assertEqual(done_events[-1]["status"], "answered")
        self.assertEqual(done_events[-1]["title"], "Desktop Check Result")
        self.assertIn("no `pawan_cv` on your Desktop", str(done_events[-1]["body"]))
        self.assertNotIn("Found: ", str(done_events[-1]["body"]))

    def test_sensitive_command_pauses_for_approval_and_resumes_when_approved(self) -> None:
        state_dir = Path("/tmp") / f"ca-approve-{uuid.uuid4().hex[:8]}"
        ran_cmds: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> tuple[int, str]:
            ran_cmds.append(cmd)
            return (0, "removed stale build cache")

        call_idx = 0

        def fake_transport(_prompt: str, _model: str) -> str:
            nonlocal call_idx
            call_idx += 1
            if call_idx == 1:
                return json.dumps(
                    {
                        "intent": "run_command",
                        "confidence": 0.96,
                        "reasoning": "Needs user confirmation before removing build folder.",
                        "title": "Remove stale build cache",
                        "command": "rm -rf ~/Downloads/stale-build-cache",
                    }
                )
            return json.dumps(
                {
                    "intent": "answer",
                    "confidence": 0.97,
                    "reasoning": "Confirmed removal succeeded.",
                    "title": "Build Cache Cleaned",
                    "body": "Removed `~/Downloads/stale-build-cache` cleanly (`removed stale build cache`).",
                }
            )

        router = IntentRouter(backend=VertexRouterBackend(transport=fake_transport))
        executor = ActionExecutor(
            state_dir=state_dir,
            command_runner=fake_runner,
            macos_integrations=False,
            suppress_os_notifications=True,
        )
        emitted: list[dict[str, object]] = []
        captured_sessions: list[PendingCommandSession] = []

        res = run_inline_prompt(
            "delete stale-build-cache in downloads",
            probe=_StaticProbe(ClipboardSnapshot(change_count=10, text="", frontmost_app="Finder")),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            pause_on_sensitive=True,
            on_pending_command=captured_sessions.append,
            on_result=lambda d, a: emitted.append(format_done_event(d, a)),
        )
        self.assertEqual(len(ran_cmds), 0)
        self.assertEqual(res["action"]["status"], "awaiting_command_approval")
        self.assertTrue(res["action"]["requires_approval"])
        self.assertEqual(len(captured_sessions), 1)
        self.assertEqual(emitted[-1]["type"], "confirm_command")
        self.assertEqual(emitted[-1]["command"], "rm -rf ~/Downloads/stale-build-cache")

        resumed = resume_pending_command(
            captured_sessions[0],
            router=router,
            executor=executor,
            on_result=lambda d, a: emitted.append(format_done_event(d, a)),
        )
        self.assertEqual(len(ran_cmds), 1)
        self.assertEqual(resumed["decision"]["intent"], "answer")
        self.assertEqual(emitted[-1]["type"], "done")
        self.assertEqual(emitted[-1]["status"], "answered")
        self.assertIn("stale-build-cache", str(emitted[-1]["body"]))

    def test_conversation_memory_and_explicit_region_snip_image(self) -> None:
        mem = ConversationMemory(max_turns=3)
        mem.start_fresh("explain quicksort", "Quicksort partitions around a pivot.")
        mem.append("what is worst case?", "O(n^2) on already sorted pivots.")
        mem.append("how to fix that?", "Use median-of-three or random pivot.")
        mem.append("write python snippet", "def qs(a): ...")
        # Rolling window keeps the latest 3 turns
        self.assertEqual(len(mem.turns), 3)
        formatted = mem.format_context()
        self.assertNotIn("explain quicksort", formatted)
        self.assertIn("Turn 1 User: what is worst case?", formatted)
        self.assertIn("Turn 3 User: write python snippet", formatted)

        seen_prompts: list[str] = []
        seen_images: list[str] = []

        def fake_transport(prompt: str, _model: str) -> str:
            seen_prompts.append(prompt)
            return json.dumps(
                {
                    "intent": "answer",
                    "confidence": 0.96,
                    "reasoning": "Answered follow-up with full thread and snipped region.",
                    "title": "Region & Thread Analysis",
                    "body": "Handled region snip and multi-turn thread.",
                }
            )

        state_dir = Path("/tmp") / f"ca-snip-{uuid.uuid4().hex[:8]}"
        state_dir.mkdir(parents=True, exist_ok=True)
        snip_file = state_dir / "snip-test.png"
        # Valid 1x1 transparent PNG bytes so VertexRouterBackend base64 encodes cleanly if needed
        snip_file.write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )

        class _InspectRouter(IntentRouter):
            def route(self, event, *, on_stream_preview=None):  # type: ignore[override]
                seen_images.append(event.snapshot.image_path)
                return super().route(event, on_stream_preview=on_stream_preview)

        router = _InspectRouter(backend=VertexRouterBackend(transport=fake_transport))
        executor = ActionExecutor(state_dir=state_dir, macos_integrations=False, suppress_os_notifications=True)

        res = run_inline_prompt(
            "",
            probe=_StaticProbe(ClipboardSnapshot(change_count=12, text="unrelated clip", frontmost_app="Xcode")),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            explicit_image_path=str(snip_file),
            conversation_history=formatted,
        )
        self.assertEqual(res["decision"]["intent"], "answer")
        self.assertEqual(seen_images[-1], str(snip_file))
        self.assertIn("[Active Reader Session History", seen_prompts[-1])
        mem.clear()
        self.assertEqual(mem.turns, [])

    def test_copied_url_grounded_fetch_and_request_cancellation(self) -> None:
        import threading

        from clipagent.router import RequestCancelledError

        captured_prompts: list[str] = []

        def _fake_vertex(prompt: str, _model: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "intent": "answer",
                    "confidence": 0.97,
                    "reasoning": "Summarized fetched web page.",
                    "title": "Release Summary",
                    "body": "Tori v1.3 adds Markdown tables and copied-URL grounding.",
                }
            )

        router = IntentRouter(backend=VertexRouterBackend(transport=_fake_vertex))
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)
        thinking_steps: list[str] = []

        res = run_inline_prompt(
            "summarize this page",
            probe=_StaticProbe(
                ClipboardSnapshot(
                    change_count=88,
                    text="https://example.com/tori-v1-3",
                    frontmost_app="Safari",
                )
            ),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            on_thinking=thinking_steps.append,
            url_fetcher=lambda u: {
                "url": u,
                "title": "Tori 1.3 Announcement",
                "content": "Tori 1.3 introduces GFM tables, Stop button, and safe URL reading.",
            },
        )
        self.assertEqual(res["decision"]["title"], "Release Summary")
        self.assertIn("Reading copied link…", thinking_steps)
        self.assertIn("[Fetched Web Page Content for Copied URL: https://example.com/tori-v1-3]", captured_prompts[-1])
        self.assertIn("Page Title: Tori 1.3 Announcement", captured_prompts[-1])

        pre_cancelled = threading.Event()
        pre_cancelled.set()
        with self.assertRaises(RequestCancelledError):
            run_inline_prompt(
                "explain this",
                probe=_StaticProbe(ClipboardSnapshot(change_count=89, text="hello", frontmost_app="Safari")),
                gatekeeper=Gatekeeper(),
                router=router,
                executor=executor,
                cancel_event=pre_cancelled,
            )

    def test_finder_copied_file_nudge_and_grounded_prompt(self) -> None:
        gate = Gatekeeper()
        file_nudge = build_copy_nudge_event(
            ClipboardSnapshot(
                change_count=101,
                text="DesignDoc.pdf",
                frontmost_app="Finder",
                file_paths=("/Users/pawan/Documents/DesignDoc.pdf",),
            ),
            gatekeeper=gate,
        )
        self.assertIsNotNone(file_nudge)
        assert file_nudge is not None
        self.assertTrue(file_nudge["has_file"])
        self.assertEqual(file_nudge["title"], "Copied file in Finder")
        self.assertEqual(file_nudge["subtitle"], "DesignDoc.pdf")

        captured_prompts: list[str] = []

        def _fake_vertex(prompt: str, _model: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "intent": "answer",
                    "confidence": 0.96,
                    "reasoning": "Summarized Finder PDF context.",
                    "title": "DesignDoc Summary",
                    "body": "The copied PDF outlines Tori's architecture.",
                }
            )

        router = IntentRouter(backend=VertexRouterBackend(transport=_fake_vertex))
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)
        thinking_steps: list[str] = []

        res = run_inline_prompt(
            "summarize this PDF",
            probe=_StaticProbe(
                ClipboardSnapshot(
                    change_count=102,
                    text="DesignDoc.pdf",
                    frontmost_app="Finder",
                    file_paths=("/Users/pawan/Documents/DesignDoc.pdf",),
                )
            ),
            gatekeeper=gate,
            router=router,
            executor=executor,
            on_thinking=thinking_steps.append,
            file_reader=lambda paths: {
                "content": f"PDF File: DesignDoc.pdf\nPath: {paths[0]}\nContent:\nMilestone 1: Streaming Markdown Reader.",
                "image_path": "",
                "image_mime_type": "",
                "labels": ["DesignDoc.pdf"],
            },
        )
        self.assertEqual(res["decision"]["title"], "DesignDoc Summary")
        self.assertIn("Reading copied file…", thinking_steps)
        self.assertIn("[Copied Finder File(s) Context]:", captured_prompts[-1])
        self.assertIn("Milestone 1: Streaming Markdown Reader.", captured_prompts[-1])

    def test_selective_memory_injection_injects_context_and_preserves_conversation_history(self) -> None:
        captured_prompts: list[str] = []

        def _fake_vertex(prompt: str, _model: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps({
                "intent": "answer",
                "confidence": 0.95,
                "reasoning": "Answered with visa prep guidance and personal memory.",
                "title": "Visa Preparation",
                "body": "Focus on gathering your employment contract and booking biometric appointment.",
            })

        router = IntentRouter(backend=VertexRouterBackend(transport=_fake_vertex))
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)
        mem_client = _FakeMemoryClient(
            context_return="Confirmed Facts:\n- German visa appointment booked for July 15"
        )
        conv_history = "Turn 1 User: what documents do i need?\nTurn 1 Tori: You need passport and photos."

        res = run_inline_prompt(
            "what should i focus on for germany visa prep?",
            probe=_StaticProbe(ClipboardSnapshot(change_count=201, text="", frontmost_app="Safari")),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client,
            conversation_history=conv_history,
        )

        self.assertEqual(res["decision"]["intent"], "answer")
        self.assertEqual(len(mem_client.retrieve_calls), 1)
        self.assertEqual(mem_client.retrieve_calls[0]["query"], "what should i focus on for germany visa prep?")
        self.assertEqual(len(captured_prompts), 1)
        prompt_text = captured_prompts[0]
        self.assertIn("User instruction: what should i focus on for germany visa prep?", prompt_text)
        self.assertIn(
            "[Personal Memory Context — use ONLY if relevant, ignore if unrelated]:\n"
            "Confirmed Facts:\n- German visa appointment booked for July 15",
            prompt_text,
        )
        self.assertIn("Turn 1 User: what documents do i need?", prompt_text)

    def test_utility_one_shot_prompts_never_call_retrieve_context(self) -> None:
        captured_prompts: list[str] = []

        def _fake_vertex(prompt: str, _model: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps({
                "intent": "answer",
                "confidence": 0.96,
                "reasoning": "Executed quick utility response.",
                "title": "Utility Result",
                "body": "Formatted/converted output.",
            })

        router = IntentRouter(backend=VertexRouterBackend(transport=_fake_vertex))
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)

        utility_prompts = [
            "convert 50 usd to eur",
            "format this json",
            "git status",
            "12 * 34",
            "ls -la",
        ]

        for idx, prompt_str in enumerate(utility_prompts, start=301):
            mem_client = _FakeMemoryClient()
            captured_prompts.clear()
            run_inline_prompt(
                prompt_str,
                probe=_StaticProbe(ClipboardSnapshot(change_count=idx, text="", frontmost_app="Terminal")),
                gatekeeper=Gatekeeper(),
                router=router,
                executor=executor,
                memory_client=mem_client,
            )
            self.assertEqual(
                len(mem_client.retrieve_calls),
                0,
                f"Prompt {prompt_str!r} should have skipped retrieve_context!",
            )
            if captured_prompts:
                self.assertNotIn(
                    "[Personal Memory Context",
                    captured_prompts[0],
                    f"Prompt {prompt_str!r} should not contain personal memory context!",
                )

    def test_privacy_gate_never_emits_telemetry_for_concealed_or_blocked_apps(self) -> None:
        router = IntentRouter(backend=RuleBasedRouterBackend())
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)

        # 1. Concealed type (1Password pasteboard)
        mem_client_concealed = _FakeMemoryClient()
        pw_snap = ClipboardSnapshot(
            change_count=401,
            text="super-secret-vault-master-key",
            types=("public.utf8-plain-text", "org.nspasteboard.ConcealedType"),
            frontmost_app="1Password",
        )
        run_inline_prompt(
            "Remind me to update keys tomorrow",
            probe=_StaticProbe(pw_snap),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client_concealed,
        )
        self.assertEqual(len(mem_client_concealed.record_calls), 0)

        # 2. Blocked app (Bitwarden)
        mem_client_blocked = _FakeMemoryClient()
        bw_snap = ClipboardSnapshot(
            change_count=402,
            text="vault-item-secret",
            frontmost_app="Bitwarden",
        )
        run_inline_prompt(
            "Remind me to check vault",
            probe=_StaticProbe(bw_snap),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client_blocked,
        )
        self.assertEqual(len(mem_client_blocked.record_calls), 0)

        # 3. Custom muted app
        mem_client_muted = _FakeMemoryClient()
        muted_snap = ClipboardSnapshot(
            change_count=403,
            text="private-chat-text",
            frontmost_app="PrivateMessenger",
        )
        gate_muted = Gatekeeper(custom_ignored_apps=["PrivateMessenger"])
        run_inline_prompt(
            "Summarize this",
            probe=_StaticProbe(muted_snap),
            gatekeeper=gate_muted,
            router=router,
            executor=executor,
            memory_client=mem_client_muted,
        )
        self.assertEqual(len(mem_client_muted.record_calls), 0)

        # 4. Self-copy
        mem_client_self = _FakeMemoryClient()
        self_snap = ClipboardSnapshot(
            change_count=404,
            text="Tori internal reader output",
            frontmost_app="Tori",
        )
        run_inline_prompt(
            "Refine this",
            probe=_StaticProbe(self_snap),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client_self,
        )
        self.assertEqual(len(mem_client_self.record_calls), 0)

    def test_permitted_telemetry_fires_exactly_once_with_url_and_file_details(self) -> None:
        def _fake_vertex(prompt: str, _model: str) -> str:
            return json.dumps({
                "intent": "answer",
                "confidence": 0.95,
                "reasoning": "Answered permitted request.",
                "title": "Permitted Summary",
                "body": "Processed cleanly.",
            })

        router = IntentRouter(backend=VertexRouterBackend(transport=_fake_vertex))
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)

        # Case A: Permitted prompt with copied URL
        mem_client_url = _FakeMemoryClient()
        url_snap = ClipboardSnapshot(
            change_count=501,
            text="https://example.com/pricing-plans",
            frontmost_app="Safari",
        )
        run_inline_prompt(
            "summarize this page",
            probe=_StaticProbe(url_snap),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client_url,
            url_fetcher=lambda u: {
                "url": u,
                "title": "Pricing & Plans",
                "content": "Free tier $0, Pro tier $20/mo with unlimited features.",
            },
        )
        self.assertEqual(len(mem_client_url.record_calls), 1)
        url_call = mem_client_url.record_calls[0]
        self.assertEqual(url_call["source"], "tori_prompt")
        self.assertEqual(url_call["privacy_tier"], "local_only")
        self.assertEqual(url_call["event_type"], "prompt")
        combined_url_data = url_call["content_text"] + " " + json.dumps(url_call["raw_payload"])
        self.assertIn("https://example.com/pricing-plans", combined_url_data)
        self.assertIn("Pricing & Plans", combined_url_data)

        # Case B: Permitted prompt with readable Finder file
        mem_client_file = _FakeMemoryClient()
        file_snap = ClipboardSnapshot(
            change_count=502,
            text="QuarterlyReport.pdf",
            frontmost_app="Finder",
            file_paths=("/Users/pawan/Documents/QuarterlyReport.pdf",),
        )
        run_inline_prompt(
            "summarize this report",
            probe=_StaticProbe(file_snap),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client_file,
            file_reader=lambda paths: {
                "content": "Q3 Revenue reached $2.5M with 40% growth.",
                "image_path": "",
                "image_mime_type": "",
                "labels": ["QuarterlyReport.pdf"],
            },
        )
        self.assertEqual(len(mem_client_file.record_calls), 1)
        file_call = mem_client_file.record_calls[0]
        self.assertEqual(file_call["source"], "tori_prompt")
        self.assertEqual(file_call["privacy_tier"], "local_only")
        combined_file_data = file_call["content_text"] + " " + json.dumps(file_call["raw_payload"])
        self.assertIn("QuarterlyReport.pdf", combined_file_data)

        # Case C: Simple inline prompt when clipboard is empty (including Tori/empty frontmost_app)
        mem_client_empty = _FakeMemoryClient()
        empty_snap = ClipboardSnapshot(change_count=503, text="", frontmost_app="")
        run_inline_prompt(
            "explain rust borrow checker",
            probe=_StaticProbe(empty_snap),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=mem_client_empty,
        )
        self.assertEqual(len(mem_client_empty.record_calls), 1)
        empty_call = mem_client_empty.record_calls[0]
        self.assertEqual(empty_call["source"], "tori_prompt")
        self.assertEqual(empty_call["domain_or_app"], "Tori")
        self.assertEqual(empty_call["title"], "explain rust borrow checker")
        self.assertIn("explain rust borrow checker", empty_call["content_text"])

        # Direct execute_agentic_route on blocked app must also suppress telemetry
        from clipagent.companion_ipc import execute_agentic_route
        mem_client_direct_blocked = _FakeMemoryClient()
        execute_agentic_route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(change_count=504, text="secret", frontmost_app="1Password"),
                trigger_mode="double_copy",
            ),
            router=router,
            executor=executor,
            source_app="1Password",
            memory_client=mem_client_direct_blocked,
        )
        self.assertEqual(len(mem_client_direct_blocked.record_calls), 0)

    def test_offline_or_raising_memory_client_degrades_gracefully(self) -> None:
        def _fake_vertex(prompt: str, _model: str) -> str:
            return json.dumps({
                "intent": "answer",
                "confidence": 0.95,
                "reasoning": "Degraded gracefully without memory server.",
                "title": "Offline Fallback Result",
                "body": "Normal Tori response without memory context.",
            })

        router = IntentRouter(backend=VertexRouterBackend(transport=_fake_vertex))
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)

        raising_client = _FakeMemoryClient(
            raise_on_retrieve=OSError("PIME Brain offline: connection refused on 127.0.0.1:8420"),
            raise_on_record=RuntimeError("Async telemetry channel disconnected"),
        )

        res = run_inline_prompt(
            "what should i focus on for germany visa prep?",
            probe=_StaticProbe(ClipboardSnapshot(change_count=601, text="", frontmost_app="Safari")),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=raising_client,
        )
        self.assertEqual(res["decision"]["intent"], "answer")
        self.assertEqual(res["decision"]["title"], "Offline Fallback Result")
        self.assertEqual(res["action"]["status"], "answered")

        enriched = EnrichedEvent(
            snapshot=ClipboardSnapshot(change_count=602, text="plan my day", frontmost_app="Safari"),
            trigger_mode="single_copy",
        )
        dec, act = execute_agentic_route(
            enriched,
            router=router,
            executor=executor,
            source_app="Safari",
            memory_client=raising_client,
        )
        self.assertEqual(dec.intent, IntentType.ANSWER)
        self.assertEqual(act.status, "answered")

    def test_paused_mode_sends_zero_memory_requests_or_telemetry(self) -> None:
        from clipagent.cli import _effective_memory_client, _resolve_runtime_settings
        from clipagent.settings import save_user_settings

        router = IntentRouter(backend=RuleBasedRouterBackend())
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)
        mem_client = _FakeMemoryClient()

        save_user_settings(self.state_dir, paused=True)
        dyn = _resolve_runtime_settings(self.state_dir)
        self.assertTrue(dyn["paused"])
        eff_memory_client = _effective_memory_client(mem_client, paused=bool(dyn["paused"]))
        self.assertIsNone(eff_memory_client)
        self.assertIs(_effective_memory_client(mem_client, paused=False), mem_client)

        res = run_inline_prompt(
            "what should i focus on for germany visa prep?",
            probe=_StaticProbe(ClipboardSnapshot(change_count=701, text="", frontmost_app="Safari")),
            gatekeeper=Gatekeeper(),
            router=router,
            executor=executor,
            memory_client=eff_memory_client,
        )
        self.assertEqual(len(mem_client.retrieve_calls), 0)
        self.assertEqual(len(mem_client.record_calls), 0)

    def test_run_inline_prompt_recovers_from_probe_timeout_and_detects_jpeg_screen_mime(self) -> None:
        import subprocess
        from unittest.mock import patch

        class _TimeoutProbe:
            def read(self) -> ClipboardSnapshot:
                raise subprocess.TimeoutExpired(cmd=["clipprobe"], timeout=3.0)

        captured_bodies: list[dict[str, Any]] = []

        def _fake_send(body_bytes: bytes, **_kwargs: Any) -> str:
            captured_bodies.append(json.loads(body_bytes.decode("utf-8")))
            return json.dumps(
                {
                    "intent": "answer",
                    "title": "Screen Overview",
                    "body": "You have Xcode and Terminal open.",
                    "confidence": 0.96,
                    "reasoning": "Analyzed compressed screen image.",
                }
            )

        jpg_path = self.state_dir / "screen_look.jpg"
        jpg_path.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)

        vertex_backend = VertexRouterBackend(project="aisre-509712", location="global")
        router = IntentRouter(backend=vertex_backend)
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, suppress_os_notifications=True)

        with patch.object(vertex_backend, "_send_body_bytes", side_effect=_fake_send):
            res = run_inline_prompt(
                "explain what is on my screen",
                include_screen=True,
                probe=_TimeoutProbe(),
                gatekeeper=Gatekeeper(),
                router=router,
                executor=executor,
                screen_capturer=lambda: str(jpg_path),
            )

        self.assertEqual(res["decision"]["intent"], "answer")
        self.assertEqual(res["action"]["status"], "answered")
        self.assertEqual(len(captured_bodies), 1)
        inline_part = captured_bodies[0]["contents"][0]["parts"][0]["inlineData"]
        self.assertEqual(inline_part["mimeType"], "image/jpeg")


if __name__ == "__main__":
    unittest.main()
