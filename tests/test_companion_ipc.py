import json
from pathlib import Path
import socket
import time
import unittest
import uuid

from clipagent.actions import ActionExecutor
from clipagent.companion_ipc import (
    CompanionIPCServer,
    build_copy_nudge_event,
    format_done_event,
    run_inline_prompt,
)
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot, IntentType, RouteDecision
from clipagent.router import IntentRouter, RuleBasedRouterBackend


class _StaticProbe:
    def __init__(self, snap: ClipboardSnapshot) -> None:
        self._snap = snap

    def read(self) -> ClipboardSnapshot:
        return self._snap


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
        self.assertTrue(nudge["can_mute_app"])
        self.assertEqual([a["label"] for a in nudge["micro_actions"]], ["Explain", "Remind me"])

        # Copying from Tori's own Reader Window should never trigger a redundant nudge
        self.assertIsNone(
            build_copy_nudge_event(
                ClipboardSnapshot(change_count=3, text="let x = 1", frontmost_app="Tori"),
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


if __name__ == "__main__":
    unittest.main()
