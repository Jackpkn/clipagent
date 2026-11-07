import json
from pathlib import Path
import socket
import threading
import time
import unittest
import uuid

from clipagent.actions import ActionExecutor
from clipagent.companion_ipc import CompanionIPCServer, format_done_event, run_clipboard_now, run_inline_prompt
from clipagent.context import ScreenpipeContextStitcher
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

    def test_recovers_stale_socket_and_falls_back_headlessly_without_clients(self) -> None:
        # Leave a stale file at sock_path
        self.sock_path.write_text("stale", encoding="utf-8")
        server = CompanionIPCServer(self.sock_path)
        server.start()
        try:
            # Broadcast with 0 clients must not raise
            server.broadcast({"type": "thinking", "subtitle": "Testing"})
            # Headless fallback: EMAIL_SEND -> draft, CALENDAR_EVENT -> approve
            email_dec = RouteDecision(
                intent=IntentType.EMAIL_SEND,
                confidence=0.95,
                reasoning="send",
                recipient="a@b.com",
                subject="Hi",
            )
            cal_dec = RouteDecision(
                intent=IntentType.CALENDAR_EVENT,
                confidence=0.95,
                reasoning="cal",
                title="Sync",
            )
            self.assertEqual(server.request_approval(email_dec, timeout=0.5), "draft")
            self.assertEqual(server.request_approval(cal_dec, timeout=0.5), "approve")
        finally:
            server.close()

    def test_roundtrip_broadcast_approval_and_client_commands_over_unix_socket(self) -> None:
        received_cmds: list[dict[str, object]] = []
        server = CompanionIPCServer(
            self.sock_path,
            on_command=lambda cmd: received_cmds.append(cmd),
        )
        server.start()
        try:
            with _open_ipc_client(server, self.sock_path) as client:
                with client.makefile("r", encoding="utf-8") as client_file:
                    time.sleep(0.05)

                    def client_responder() -> None:
                        for line in client_file:
                            msg = json.loads(line)
                            if msg.get("type") == "approval_request":
                                reply = {
                                    "type": "approval_response",
                                    "request_id": msg["request_id"],
                                    "choice": "approve",
                                }
                                client.sendall((json.dumps(reply) + "\n").encode("utf-8"))
                                break

                    t = threading.Thread(target=client_responder, daemon=True)
                    t.start()

                    dec = RouteDecision(
                        intent=IntentType.CALENDAR_EVENT,
                        confidence=0.92,
                        reasoning="Schedule review",
                        title="Design Review",
                        due_date="tomorrow at 4pm",
                    )
                    choice = server.request_approval(dec, timeout=2.0)
                    self.assertEqual(choice, "approve")
                    t.join(timeout=1.0)

                    # Client sends prompt_submit command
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

    def test_approval_timeout_resolves_safely_without_hanging(self) -> None:
        server = CompanionIPCServer(self.sock_path)
        server.start()
        try:
            with _open_ipc_client(server, self.sock_path) as _client:
                time.sleep(0.05)

                dec = RouteDecision(
                    intent=IntentType.CALENDAR_EVENT,
                    confidence=0.9,
                    reasoning="Schedule sync",
                    title="Team Sync",
                )
                # Client never replies -> must time out to "cancel" cleanly
                choice = server.request_approval(dec, timeout=0.15)
                self.assertEqual(choice, "cancel")
        finally:
            server.close()

    def test_inline_prompt_routes_even_when_clipboard_is_empty_and_strips_clipboard_secrets(self) -> None:
        empty_probe = _StaticProbe(ClipboardSnapshot(change_count=1, text="", frontmost_app="Finder"))
        gate = Gatekeeper()
        stitcher = ScreenpipeContextStitcher(state_dir=self.state_dir)
        router = IntentRouter(backend=RuleBasedRouterBackend())
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False)

        res = run_inline_prompt(
            "Remind me to review the owl animation tomorrow morning",
            probe=empty_probe,
            gatekeeper=gate,
            stitcher=stitcher,
            router=router,
            executor=executor,
        )
        self.assertEqual(res["decision"]["intent"], "todo_task")
        self.assertEqual(res["action"]["status"], "created_todo")

        # When clipboard holds a secret API key, inline prompt must withhold clipboard text!
        secret_probe = _StaticProbe(
            ClipboardSnapshot(
                change_count=2,
                text="sk-proj-1234567890abcdefghijklmnop",
                frontmost_app="Terminal",
            )
        )
        seen_texts: list[str] = []

        class _SpyRouter:
            name = "spy"

            def classify(self, event):
                seen_texts.append(event.snapshot.text)
                return RuleBasedRouterBackend().classify(event)

        run_inline_prompt(
            "Remind me to rotate deployment keys tomorrow",
            probe=secret_probe,
            gatekeeper=gate,
            stitcher=stitcher,
            router=IntentRouter(backend=_SpyRouter()),
            executor=executor,
        )
        self.assertEqual(len(seen_texts), 1)
        self.assertNotIn("sk-proj-", seen_texts[0])

    def test_queued_inline_prompt_requiring_same_socket_approval_never_deadlocks(self) -> None:
        import queue

        cmd_q: queue.Queue[dict[str, object]] = queue.Queue()
        server = CompanionIPCServer(self.sock_path, on_command=cmd_q.put)
        server.start()
        try:
            with _open_ipc_client(server, self.sock_path) as client:
                with client.makefile("r", encoding="utf-8") as client_file:
                    time.sleep(0.05)

                    events_seen: list[dict[str, object]] = []

                    def ui_loop() -> None:
                        for line in client_file:
                            msg = json.loads(line)
                            events_seen.append(msg)
                            if msg.get("type") == "approval_request":
                                client.sendall(
                                    (
                                        json.dumps(
                                            {
                                                "type": "approval_response",
                                                "request_id": msg["request_id"],
                                                "choice": "approve",
                                            }
                                        )
                                        + "\n"
                                    ).encode("utf-8")
                                )
                            elif msg.get("type") == "done":
                                break

                    ui_thread = threading.Thread(target=ui_loop, daemon=True)
                    ui_thread.start()

                    client.sendall(
                        (
                            json.dumps({"type": "prompt_submit", "instruction": "Schedule a meeting tomorrow at 3pm"})
                            + "\n"
                        ).encode("utf-8")
                    )
                    cmd = cmd_q.get(timeout=1.5)
                    executor = ActionExecutor(
                        state_dir=self.state_dir,
                        approval_prompt=server.request_approval,
                        macos_integrations=False,
                        dry_run=False,
                    )
                    res = run_inline_prompt(
                        str(cmd["instruction"]),
                        probe=_StaticProbe(ClipboardSnapshot(change_count=5, text="", frontmost_app="ClipAgent")),
                        gatekeeper=Gatekeeper(),
                        stitcher=ScreenpipeContextStitcher(state_dir=self.state_dir),
                        router=IntentRouter(backend=RuleBasedRouterBackend()),
                        executor=executor,
                        on_thinking=lambda sub: server.broadcast({"type": "thinking", "subtitle": sub}),
                        on_result=lambda dec, act: server.broadcast(format_done_event(dec, act)),
                    )
                    self.assertEqual(res["action"]["status"], "scheduled_calendar_item")
                    ui_thread.join(timeout=2.0)
                    self.assertTrue(any(e.get("type") == "thinking" for e in events_seen))
                    self.assertTrue(any(e.get("type") == "approval_request" for e in events_seen))
                    self.assertTrue(
                        any(e.get("type") == "done" and e.get("title") == "Event scheduled" for e in events_seen)
                    )
        finally:
            server.close()

    def test_run_clipboard_now_handles_empty_and_general_clipboard_text(self) -> None:
        gate = Gatekeeper()
        stitcher = ScreenpipeContextStitcher(state_dir=self.state_dir)
        router = IntentRouter(backend=RuleBasedRouterBackend())
        executor = ActionExecutor(state_dir=self.state_dir, macos_integrations=False, dry_run=False)
        events: list[dict[str, object]] = []
        empty_res = run_clipboard_now(
            probe=_StaticProbe(ClipboardSnapshot(change_count=1, text='', frontmost_app='Finder')),
            gatekeeper=gate,
            stitcher=stitcher,
            router=router,
            executor=executor,
            on_result=lambda d, a: events.append(format_done_event(d, a)),
        )
        self.assertFalse(empty_res['gate']['allowed'])
        self.assertEqual(events[-1]['title'], 'No action needed')

        thinking_seen: list[str] = []
        note_res = run_clipboard_now(
            probe=_StaticProbe(ClipboardSnapshot(change_count=2, text='Quick architecture note for v4', frontmost_app='Notes')),
            gatekeeper=gate,
            stitcher=stitcher,
            router=router,
            executor=executor,
            on_thinking=thinking_seen.append,
            on_result=lambda d, a: events.append(format_done_event(d, a)),
        )
        self.assertEqual(thinking_seen, ['Thinking…'])
        self.assertTrue(note_res['gate']['allowed'])
        self.assertEqual(note_res['action']['status'], 'saved_note')


if __name__ == "__main__":
    unittest.main()
