from __future__ import annotations

import json
from pathlib import Path
import socket
import time
from typing import Any
import unittest
import uuid

from clipagent.companion_ipc import (
    CompanionIPCServer,
    format_watch_alert_event,
)
from clipagent.cli import (
    handle_watch_alert_response_command,
    poll_and_broadcast_watch_alerts,
)


class _SpyMemoryClient:
    def __init__(
        self,
        *,
        notifications: list[dict[str, Any]] | None = None,
        respond_return: dict[str, Any] | None = None,
        raise_on_poll: Exception | None = None,
        raise_on_respond: Exception | None = None,
    ) -> None:
        self.notifications = list(notifications) if notifications is not None else []
        self.respond_return = respond_return
        self.raise_on_poll = raise_on_poll
        self.raise_on_respond = raise_on_respond
        self.poll_calls: int = 0
        self.respond_calls: list[dict[str, Any]] = []

    def poll_notifications(self, limit: int = 20) -> list[dict[str, Any]]:
        self.poll_calls += 1
        if self.raise_on_poll is not None:
            raise self.raise_on_poll
        return list(self.notifications)

    def respond_watch_alert(
        self,
        notification_id: str,
        intent_id: str | None,
        open_loop_id: str | None,
        action: str,
    ) -> dict[str, Any] | None:
        self.respond_calls.append(
            {
                "notification_id": notification_id,
                "intent_id": intent_id,
                "open_loop_id": open_loop_id,
                "action": action,
            }
        )
        if self.raise_on_respond is not None:
            raise self.raise_on_respond
        return self.respond_return


class _SpyIPCServer:
    def __init__(self) -> None:
        self.broadcasts: list[dict[str, Any]] = []

    def broadcast(self, event: dict[str, Any]) -> None:
        self.broadcasts.append(dict(event))


def _open_ipc_client(server: CompanionIPCServer, sock_path: Path) -> socket.socket:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.connect(str(sock_path))
        deadline = time.monotonic() + 2.0
        while not server.has_clients and time.monotonic() < deadline:
            time.sleep(0.005)
        return client
    except (PermissionError, OSError):
        client.close()
        srv_end, cli_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        server.attach_socket(srv_end)
        return cli_end


class WatchAlertIPCTests(unittest.TestCase):
    def test_format_watch_alert_event_full_fields(self) -> None:
        raw = {
            "notification_id": "notif-001",
            "intent_id": "intent-42",
            "open_loop_id": "loop-99",
            "title": "  Prepare German Visa  ",
            "summary": "  Appointment scheduled for July 15. Check checklist.  ",
            "evidence_urls": [
                "https://germany.diplo.de/visa",
                "  ",
                "https://service2.diplo.de/appointment",
            ],
        }
        ev = format_watch_alert_event(raw)
        self.assertEqual(
            ev,
            {
                "type": "watch_alert",
                "notification_id": "notif-001",
                "intent_id": "intent-42",
                "open_loop_id": "loop-99",
                "title": "Prepare German Visa",
                "summary": "Appointment scheduled for July 15. Check checklist.",
                "evidence_urls": [
                    "https://germany.diplo.de/visa",
                    "https://service2.diplo.de/appointment",
                ],
            },
        )

    def test_format_watch_alert_event_fallbacks_and_empty_fields(self) -> None:
        raw = {
            "id": "notif-fallback-id",
            "intent_id": "   ",
            "open_loop_id": None,
            "evidence_urls": [
                "https://single-url.example.com",
                "javascript:alert(1)",
                "file:///etc/passwd",
            ],
        }
        ev = format_watch_alert_event(raw)
        self.assertEqual(ev["type"], "watch_alert")
        self.assertEqual(ev["notification_id"], "notif-fallback-id")
        self.assertIsNone(ev["intent_id"])
        self.assertIsNone(ev["open_loop_id"])
        self.assertEqual(ev["title"], "")
        self.assertEqual(ev["summary"], "")
        self.assertEqual(ev["evidence_urls"], ["https://single-url.example.com"])

        # Completely empty dict
        empty_ev = format_watch_alert_event({})
        self.assertEqual(
            empty_ev,
            {
                "type": "watch_alert",
                "notification_id": "",
                "intent_id": None,
                "open_loop_id": None,
                "title": "",
                "summary": "",
                "evidence_urls": [],
            },
        )

    def test_companion_ipc_server_roundtrip_watch_alert_and_response(self) -> None:
        sock_path = Path("/tmp") / f"tori-test-{uuid.uuid4().hex[:8]}.sock"
        received_commands: list[dict[str, Any]] = []

        def _on_cmd(cmd: dict[str, Any]) -> None:
            received_commands.append(cmd)

        server = CompanionIPCServer(sock_path, on_command=_on_cmd)
        server.start()
        try:
            with _open_ipc_client(server, sock_path) as client:
                client.settimeout(2.0)

                # 1. Server broadcasts watch_alert event
                alert_payload = {
                    "type": "watch_alert",
                    "notification_id": "notif-ipc-1",
                    "intent_id": "int-1",
                    "open_loop_id": "loop-1",
                    "title": "Review Taxes",
                    "summary": "Draft plan ready",
                    "evidence_urls": ["https://irs.gov"],
                }
                server.broadcast(alert_payload)

                # 2. Client receives newline-delimited event
                buf = b""
                while b"\n" not in buf:
                    chunk = client.recv(4096)
                    self.assertTrue(bool(chunk), "Expected data from server broadcast")
                    buf += chunk
                line, _ = buf.split(b"\n", 1)
                parsed_event = json.loads(line.decode("utf-8"))
                self.assertEqual(parsed_event, alert_payload)

                # 3. Client sends watch_alert_response command
                resp_cmd = {
                    "type": "watch_alert_response",
                    "notification_id": "notif-ipc-1",
                    "intent_id": "int-1",
                    "open_loop_id": "loop-1",
                    "action": "confirm_goal",
                }
                client.sendall((json.dumps(resp_cmd) + "\n").encode("utf-8"))

                # 4. Server dispatches on_command
                deadline = time.monotonic() + 2.0
                while not received_commands and time.monotonic() < deadline:
                    time.sleep(0.01)

                self.assertEqual(len(received_commands), 1)
                self.assertEqual(received_commands[0], resp_cmd)
        finally:
            server.close()
            sock_path.unlink(missing_ok=True)

    def test_deduplication_review_focus_4(self) -> None:
        """Repeated polls for the same pending ID broadcast once; new ID triggers second broadcast."""
        notif_item = {
            "notification_id": "notif-001",
            "intent_id": "int-1",
            "open_loop_id": "loop-1",
            "title": "Career Target",
            "summary": "Follow up on referral",
            "status": "pending",
        }
        spy_memory = _SpyMemoryClient(notifications=[notif_item])
        spy_ipc = _SpyIPCServer()
        active_ids: set[str] = set()

        # First poll: broadcasts notif-001
        res1 = poll_and_broadcast_watch_alerts(spy_memory, spy_ipc, active_watch_ids=active_ids)
        self.assertEqual(len(res1), 1)
        self.assertEqual(res1[0]["notification_id"], "notif-001")
        self.assertEqual(len(spy_ipc.broadcasts), 1)
        self.assertIn("notif-001", active_ids)

        # Second poll with identical pending item: 0 broadcasts
        res2 = poll_and_broadcast_watch_alerts(spy_memory, spy_ipc, active_watch_ids=active_ids)
        self.assertEqual(len(res2), 0)
        self.assertEqual(len(spy_ipc.broadcasts), 1)

        # Third poll with identical pending item: 0 broadcasts
        res3 = poll_and_broadcast_watch_alerts(spy_memory, spy_ipc, active_watch_ids=active_ids)
        self.assertEqual(len(res3), 0)
        self.assertEqual(len(spy_ipc.broadcasts), 1)

        # Fourth poll: new notification arrives alongside notif-001
        notif_item_2 = {
            "id": "notif-002",
            "intent_id": "int-2",
            "open_loop_id": "loop-2",
            "title": "Apartment Hunt",
            "summary": "Check listings",
            "status": "pending",
        }
        spy_memory.notifications = [notif_item, notif_item_2]
        res4 = poll_and_broadcast_watch_alerts(spy_memory, spy_ipc, active_watch_ids=active_ids)
        self.assertEqual(len(res4), 1)
        self.assertEqual(res4[0]["notification_id"], "notif-002")
        self.assertEqual(len(spy_ipc.broadcasts), 2)
        self.assertIn("notif-001", active_ids)
        self.assertIn("notif-002", active_ids)

    def test_paused_suppresses_poll_completely(self) -> None:
        """paused=True suppresses poll_notifications calls and IPC broadcasts completely."""
        spy_memory = _SpyMemoryClient(
            notifications=[
                {"notification_id": "notif-p1", "title": "Alert", "status": "pending"}
            ]
        )
        spy_ipc = _SpyIPCServer()
        active_ids: set[str] = set()

        res = poll_and_broadcast_watch_alerts(
            spy_memory, spy_ipc, active_watch_ids=active_ids, paused=True
        )
        self.assertEqual(res, [])
        self.assertEqual(spy_memory.poll_calls, 0)
        self.assertEqual(len(spy_ipc.broadcasts), 0)
        self.assertEqual(len(active_ids), 0)

    def test_draft_plan_action_review_focus_5(self) -> None:
        """draft_plan broadcasts done card with status='answered' and markdown draft link."""
        fake_result = {
            "action": "draft_plan",
            "notification_id": "notif-plan-1",
            "open_loop_id": "loop-plan-1",
            "draft_path": "/Users/user/.pime/drafts/2026-11-14-career-plan.md",
            "content": "# Career Plan\n\n## Milestone 1: Finish Portfolio\n- Item A\n- Item B",
            "summary": "Action plan draft generated",
            "status": "draft_created",
            "ack": {"status": "confirmed"},
        }
        spy_memory = _SpyMemoryClient(respond_return=fake_result)
        spy_ipc = _SpyIPCServer()
        active_ids: set[str] = {"notif-plan-1"}

        cmd = {
            "type": "watch_alert_response",
            "notification_id": "notif-plan-1",
            "intent_id": "intent-10",
            "open_loop_id": "loop-plan-1",
            "action": "draft_plan",
        }
        out = handle_watch_alert_response_command(
            cmd,
            memory_client=spy_memory,
            ipc=spy_ipc,
            active_watch_ids=active_ids,
        )
        self.assertEqual(out, fake_result)
        self.assertEqual(len(spy_memory.respond_calls), 1)
        self.assertEqual(
            spy_memory.respond_calls[0],
            {
                "notification_id": "notif-plan-1",
                "intent_id": "intent-10",
                "open_loop_id": "loop-plan-1",
                "action": "draft_plan",
            },
        )

        self.assertEqual(len(spy_ipc.broadcasts), 1)
        card = spy_ipc.broadcasts[0]
        self.assertEqual(card["type"], "done")
        self.assertEqual(card["status"], "answered")  # Critical for Swift hasExpandableCard
        self.assertEqual(card["title"], "Action Plan Draft")
        self.assertEqual(card["subtitle"], "Saved to 2026-11-14-career-plan.md")
        self.assertIn("[Open Draft](file:///Users/user/.pime/drafts/2026-11-14-career-plan.md)", card["body"])
        self.assertIn("## Milestone 1: Finish Portfolio", card["body"])
        self.assertFalse(card["can_undo"])

    def test_feedback_actions_confirm_not_relevant_snooze(self) -> None:
        """confirm_goal, not_relevant, and snooze_30d broadcast concise status='info' pills."""
        actions_expected = [
            ("confirm_goal", "confirmed", "Goal confirmed", "Updated in PIME memory"),
            ("not_relevant", "dismissed", "Marked not relevant", "Dismissed open loop alert"),
            ("snooze_30d", "snoozed", "Snoozed for 30 days", "Will not alert on this goal for a month"),
        ]

        for action_name, expected_status, expected_title, expected_sub in actions_expected:
            with self.subTest(action=action_name):
                fake_ret = {
                    "action": action_name,
                    "notification_id": "notif-action-1",
                    "status": expected_status,
                    "ack": {"status": expected_status},
                }
                spy_memory = _SpyMemoryClient(respond_return=fake_ret)
                spy_ipc = _SpyIPCServer()
                active_ids: set[str] = {"notif-action-1"}

                cmd = {
                    "type": "watch_alert_response",
                    "notification_id": "notif-action-1",
                    "intent_id": "intent-x",
                    "open_loop_id": "loop-x",
                    "action": action_name,
                }
                out = handle_watch_alert_response_command(
                    cmd,
                    memory_client=spy_memory,
                    ipc=spy_ipc,
                    active_watch_ids=active_ids,
                )
                self.assertEqual(out, fake_ret)
                self.assertEqual(len(spy_memory.respond_calls), 1)
                self.assertEqual(spy_memory.respond_calls[0]["action"], action_name)

                self.assertEqual(len(spy_ipc.broadcasts), 1)
                pill = spy_ipc.broadcasts[0]
                self.assertEqual(pill["type"], "done")
                self.assertEqual(pill["status"], "info")
                self.assertEqual(pill["title"], expected_title)
                self.assertEqual(pill["subtitle"], expected_sub)
                self.assertEqual(pill["body"], "")
                self.assertFalse(pill["can_undo"])

    def test_offline_failing_memory_client_graceful_recovery(self) -> None:
        """poll_notifications raising or respond_watch_alert failing returns fallback without raising."""
        # 1. poll_notifications raises ConnectionRefusedError
        failing_poll_memory = _SpyMemoryClient(raise_on_poll=ConnectionRefusedError("Brain offline"))
        spy_ipc = _SpyIPCServer()
        active_ids: set[str] = set()

        res = poll_and_broadcast_watch_alerts(
            failing_poll_memory, spy_ipc, active_watch_ids=active_ids
        )
        self.assertEqual(res, [])
        self.assertEqual(len(spy_ipc.broadcasts), 0)

        # 2. respond_watch_alert returns None (offline/401) on draft_plan
        offline_respond_memory = _SpyMemoryClient(respond_return=None)
        cmd_draft = {
            "type": "watch_alert_response",
            "notification_id": "notif-err-1",
            "action": "draft_plan",
        }
        res_draft = handle_watch_alert_response_command(
            cmd_draft,
            memory_client=offline_respond_memory,
            ipc=spy_ipc,
            active_watch_ids=active_ids,
        )
        self.assertIsNone(res_draft)
        self.assertEqual(len(spy_ipc.broadcasts), 1)
        err_pill = spy_ipc.broadcasts[0]
        self.assertEqual(err_pill["type"], "done")
        self.assertEqual(err_pill["status"], "info")
        self.assertEqual(err_pill["title"], "Could not draft action plan")

        # 3. respond_watch_alert raises TimeoutError on confirm_goal
        raising_respond_memory = _SpyMemoryClient(raise_on_respond=TimeoutError("Timed out"))
        spy_ipc.broadcasts.clear()
        cmd_confirm = {
            "type": "watch_alert_response",
            "notification_id": "notif-err-2",
            "action": "confirm_goal",
        }
        res_confirm = handle_watch_alert_response_command(
            cmd_confirm,
            memory_client=raising_respond_memory,
            ipc=spy_ipc,
            active_watch_ids=active_ids,
        )
        self.assertIsNone(res_confirm)
        self.assertEqual(len(spy_ipc.broadcasts), 1)
        err_pill_2 = spy_ipc.broadcasts[0]
        self.assertEqual(err_pill_2["type"], "done")
        self.assertEqual(err_pill_2["status"], "info")
        self.assertEqual(err_pill_2["title"], "PIME Brain unavailable")

        # 4. memory_client is None
        spy_ipc.broadcasts.clear()
        res_none = handle_watch_alert_response_command(
            cmd_confirm,
            memory_client=None,
            ipc=spy_ipc,
            active_watch_ids=active_ids,
        )
        self.assertIsNone(res_none)
        self.assertEqual(len(spy_ipc.broadcasts), 1)

    def test_invalid_command_payload_safety(self) -> None:
        """Invalid notification_id or action emits safe info pill and returns None."""
        spy_memory = _SpyMemoryClient()
        spy_ipc = _SpyIPCServer()
        active_ids: set[str] = set()

        bad_cmd = {"type": "watch_alert_response", "notification_id": "", "action": "unknown"}
        out = handle_watch_alert_response_command(
            bad_cmd,
            memory_client=spy_memory,
            ipc=spy_ipc,
            active_watch_ids=active_ids,
        )
        self.assertIsNone(out)
        self.assertEqual(len(spy_memory.respond_calls), 0)
        self.assertEqual(len(spy_ipc.broadcasts), 1)
        self.assertEqual(spy_ipc.broadcasts[0]["status"], "info")
        self.assertEqual(spy_ipc.broadcasts[0]["title"], "Invalid alert action")

    def test_active_watch_ids_bounded_growth(self) -> None:
        """Set pruning triggers when active_watch_ids exceeds 500, preserving current returned IDs."""
        current_item = {"notification_id": "active-current", "status": "pending"}
        spy_memory = _SpyMemoryClient(notifications=[current_item])
        spy_ipc = _SpyIPCServer()

        # Seed with 550 dummy stale IDs
        active_ids: set[str] = {f"stale-{i}" for i in range(550)}
        active_ids.add("active-current")

        poll_and_broadcast_watch_alerts(spy_memory, spy_ipc, active_watch_ids=active_ids)
        self.assertLessEqual(len(active_ids), 500)
        self.assertIn("active-current", active_ids)


if __name__ == "__main__":
    unittest.main()
