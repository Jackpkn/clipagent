"""Tests for zero-dependency Python stdlib MemoryClient bridge (Task 1)."""

from __future__ import annotations

from datetime import datetime, timezone
import http.server
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from typing import Any
import unittest
import urllib.parse

from clipagent.memory_client import (
    MemoryClient,
    read_pime_auth_token,
    should_inject_memory,
)


class MockBrainServer(http.server.ThreadingHTTPServer):
    """Threaded mock HTTP server tracking requests."""

    def __init__(self, server_address, RequestHandlerClass):
        super().__init__(server_address, RequestHandlerClass)
        self.requests_log: list[dict[str, Any]] = []
        self.auth_token: str | None = "test-secret-token"
        self.simulate_slow: bool = False
        self.force_auth_error: bool = False
        self.fail_draft: bool = False
        self.fail_ack: bool = False
        self.events_received: list[dict[str, Any]] = []

    def handle_error(self, request, client_address) -> None:
        """Suppress benign socket disconnect exceptions during client timeouts."""
        pass


class MockBrainHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler for mock PIME Brain service."""

    server: MockBrainServer

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress default stderr HTTP request logging in test output."""
        return

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length > 0:
            raw = self.rfile.read(content_length).decode("utf-8")
            return json.loads(raw)
        return {}

    def _send_json(self, status_code: int, data: Any) -> None:
        try:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        self.server.requests_log.append({
            "method": "GET",
            "path": parsed.path,
            "query": parsed.query,
            "headers": dict(self.headers),
        })

        if self.server.simulate_slow:
            time.sleep(0.5)

        if self.server.force_auth_error:
            self._send_json(401, {"detail": "Invalid or missing Bearer token"})
            return

        auth = self.headers.get("Authorization", "")
        if self.server.auth_token and auth != f"Bearer {self.server.auth_token}":
            self._send_json(401, {"detail": "Unauthorized"})
            return

        if parsed.path == "/v1/notifications":
            qs = urllib.parse.parse_qs(parsed.query)
            limit = int(qs.get("limit", ["20"])[0])
            status = qs.get("status", ["pending"])[0]
            items = [
                {
                    "id": "notif-001",
                    "open_loop_id": "loop-001",
                    "intent_id": "intent-001",
                    "title": "German Visa Deadline Approaching",
                    "summary": "Consulate appointment slots open for Q1.",
                    "evidence_urls": ["https://berlin.de/visa"],
                    "status": status,
                    "created_at": "2026-11-14T10:00:00Z",
                }
            ]
            self._send_json(200, items[:limit])
            return

        self._send_json(404, {"detail": "Not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        body = self._read_json_body()
        self.server.requests_log.append({
            "method": "POST",
            "path": parsed.path,
            "query": parsed.query,
            "headers": dict(self.headers),
            "body": body,
        })

        if self.server.simulate_slow:
            time.sleep(0.5)

        if self.server.force_auth_error:
            self._send_json(401, {"detail": "Invalid or missing Bearer token"})
            return

        auth = self.headers.get("Authorization", "")
        if self.server.auth_token and auth != f"Bearer {self.server.auth_token}":
            self._send_json(401, {"detail": "Unauthorized"})
            return

        if parsed.path == "/v1/events":
            self.server.events_received.append(body)
            self._send_json(202, {"status": "accepted", "count": 1})
            return

        if parsed.path == "/v1/context/retrieve":
            query = body.get("query", "")
            if "empty" in query:
                self._send_json(200, {
                    "query": query,
                    "l0_brief": "",
                    "l1_brief": "",
                    "confirmed_facts": [],
                    "active_hypotheses": [],
                    "world_claims": [],
                    "procedural_skills": [],
                })
                return

            self._send_json(200, {
                "query": query,
                "l0_brief": "Senior software engineer based in Berlin.",
                "l1_brief": "Active goal: Complete German Blue Card application.",
                "confirmed_facts": [
                    "Job offer from TechCorp in Berlin",
                    "Passport valid until 2030",
                ],
                "active_hypotheses": [
                    {"title": "Blue Card Relocation", "latent_goal": "Relocate to Germany"}
                ],
                "world_claims": [
                    {"claim_text": "Embassy appointment wait time is ~4 weeks"}
                ],
                "procedural_skills": [
                    {"name": "Visa Prep", "detail": "Prepare certified translations"},
                    {"name": "Housing Search", "guidance": "Shortlist Kreuzberg flats"},
                ],
            })
            return

        if parsed.path.startswith("/v1/notifications/") and parsed.path.endswith("/ack"):
            if self.server.fail_ack:
                self._send_json(500, {"detail": "Ack failed"})
                return
            parts = parsed.path.strip("/").split("/")
            notif_id = parts[2]
            self._send_json(200, {
                "status": "acknowledged",
                "notification_id": notif_id,
                "ack_status": body.get("status", "confirmed"),
            })
            return

        if parsed.path.startswith("/v1/intents/") and parsed.path.endswith("/feedback"):
            parts = parsed.path.strip("/").split("/")
            intent_id = parts[2]
            self._send_json(200, {
                "id": intent_id,
                "action": body.get("action"),
                "status": "updated",
            })
            return

        if parsed.path.startswith("/v1/open_loops/") and parsed.path.endswith("/draft"):
            if self.server.fail_draft:
                self._send_json(500, {"detail": "Draft generation failed"})
                return
            parts = parsed.path.strip("/").split("/")
            loop_id = parts[2]
            draft_file = Path(tempfile.gettempdir()) / f"pime_draft_{loop_id}.md"
            draft_content = f"# Action Plan for Open Loop {loop_id}\n\n1. Schedule embassy slot\n2. Submit documents"
            draft_file.write_text(draft_content, encoding="utf-8")
            self._send_json(200, {
                "status": "draft_created",
                "draft_path": str(draft_file),
                "content": draft_content,
            })
            return

        self._send_json(404, {"detail": "Not found"})


class MemoryClientTests(unittest.TestCase):
    """Test suite for stdlib MemoryClient, token resolution, and heuristics."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.pime_dir = Path(self.tmp_dir.name)
        # Setup mock server on random loopback port
        self.server = MockBrainServer(("127.0.0.1", 0), MockBrainHandler)
        self.server_port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.server_port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

        # Seed valid auth_token by default
        (self.pime_dir / "auth_token").write_text("test-secret-token\n", encoding="utf-8")

    def tearDown(self) -> None:
        if hasattr(self, "server") and self.server:
            self.server.shutdown()
            self.server.server_close()
        if hasattr(self, "server_thread") and self.server_thread:
            self.server_thread.join(timeout=2.0)
        self.tmp_dir.cleanup()

    # ------------------------------------------------------------------------
    # Review Focus #1: Offline / Unreachable Brain Degradation
    # ------------------------------------------------------------------------

    def test_unreachable_port_fails_silently_and_fast(self) -> None:
        """Unreachable port fails in <0.25s returning None / [] without raising."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            unused_port = s.getsockname()[1]

        client = MemoryClient(
            base_url=f"http://127.0.0.1:{unused_port}",
            pime_dir=self.pime_dir,
            connect_timeout=0.15,
            read_timeout=0.8,
        )

        t0 = time.monotonic()
        ctx = client.retrieve_context("what should i focus on for germany visa prep?")
        notifs = client.poll_notifications()
        resp = client.respond_watch_alert("notif-1", "intent-1", "loop-1", "confirm_goal")
        client.record_event_async("tori", "prompt", "Test title", "content")
        elapsed = time.monotonic() - t0

        self.assertIsNone(ctx)
        self.assertEqual(notifs, [])
        self.assertIsNone(resp)
        self.assertLess(elapsed, 0.25, f"Unreachable port took too long: {elapsed:.3f}s")

    def test_slow_server_exceeding_read_timeout_fails_gracefully(self) -> None:
        """Slow server exceeding read_timeout fails cleanly without hanging or raising."""
        self.server.simulate_slow = True
        client = MemoryClient(
            base_url=self.base_url,
            pime_dir=self.pime_dir,
            connect_timeout=0.15,
            read_timeout=0.1,
        )

        t0 = time.monotonic()
        ctx = client.retrieve_context("test query")
        elapsed = time.monotonic() - t0

        self.assertIsNone(ctx)
        self.assertLess(elapsed, 0.35, f"Timeout handling took too long: {elapsed:.3f}s")

    # ------------------------------------------------------------------------
    # Review Focus #3: Auth Token Resolution, Invalidation & 401/403 Handling
    # ------------------------------------------------------------------------

    def test_read_pime_auth_token_precedence_and_fallback(self) -> None:
        """read_pime_auth_token checks auth_token first, then brain.token, else None."""
        test_dir = self.pime_dir / "tokens_test"
        test_dir.mkdir()

        # Empty dir returns None
        self.assertIsNone(read_pime_auth_token(test_dir))

        # brain.token fallback
        brain_token = test_dir / "brain.token"
        brain_token.write_text("brain-token-value\n", encoding="utf-8")
        self.assertEqual(read_pime_auth_token(test_dir), "brain-token-value")

        # auth_token takes precedence
        auth_token = test_dir / "auth_token"
        auth_token.write_text("primary-auth-token\n", encoding="utf-8")
        self.assertEqual(read_pime_auth_token(test_dir), "primary-auth-token")

    def test_token_resolution_env_vars_and_corrupt_files(self) -> None:
        """PIME_AUTH_TOKEN/PIME_DIR env vars and corrupt non-UTF8 files handle gracefully."""
        test_dir = self.pime_dir / "env_token_test"
        test_dir.mkdir()

        # Non-UTF8 corrupt bytes in auth_token falls back to brain.token
        (test_dir / "auth_token").write_bytes(b"\xff\xfe\x00\x00corrupt")
        (test_dir / "brain.token").write_text("fallback-brain-token\n", encoding="utf-8")
        self.assertEqual(read_pime_auth_token(test_dir), "fallback-brain-token")

        # When brain.token also absent, returns None
        (test_dir / "brain.token").unlink()
        self.assertIsNone(read_pime_auth_token(test_dir))

        # PIME_DIR resolution
        orig_pime_dir = os.environ.get("PIME_DIR")
        orig_pime_auth_token = os.environ.get("PIME_AUTH_TOKEN")
        try:
            pime_env_dir = self.pime_dir / "from_pime_dir"
            pime_env_dir.mkdir()
            (pime_env_dir / "auth_token").write_text("token-from-pime-dir\n", encoding="utf-8")
            os.environ["PIME_DIR"] = str(pime_env_dir)
            if "PIME_AUTH_TOKEN" in os.environ:
                del os.environ["PIME_AUTH_TOKEN"]
            self.assertEqual(read_pime_auth_token(None), "token-from-pime-dir")

            # PIME_AUTH_TOKEN resolution when no files exist
            empty_dir = self.pime_dir / "empty_env_dir"
            empty_dir.mkdir()
            os.environ["PIME_DIR"] = str(empty_dir)
            os.environ["PIME_AUTH_TOKEN"] = "env-secret-token"
            self.assertEqual(read_pime_auth_token(None), "env-secret-token")
        finally:
            if orig_pime_dir is not None:
                os.environ["PIME_DIR"] = orig_pime_dir
            else:
                os.environ.pop("PIME_DIR", None)
            if orig_pime_auth_token is not None:
                os.environ["PIME_AUTH_TOKEN"] = orig_pime_auth_token
            else:
                os.environ.pop("PIME_AUTH_TOKEN", None)

    def test_missing_or_invalid_auth_token_swallows_cleanly(self) -> None:
        """Missing token or 401/403 server response swallows auth errors cleanly."""
        empty_dir = self.pime_dir / "empty_dir"
        empty_dir.mkdir()
        client_no_token = MemoryClient(
            base_url=self.base_url,
            pime_dir=empty_dir,
        )
        self.assertIsNone(client_no_token.retrieve_context("what should i focus on?"))
        self.assertEqual(client_no_token.poll_notifications(), [])
        self.assertIsNone(
            client_no_token.respond_watch_alert("notif-1", "intent-1", "loop-1", "confirm_goal")
        )

        self.server.force_auth_error = True
        client_auth_err = MemoryClient(
            base_url=self.base_url,
            pime_dir=self.pime_dir,
        )
        self.assertIsNone(client_auth_err.retrieve_context("germany visa query"))
        self.assertEqual(client_auth_err.poll_notifications(), [])
        self.assertIsNone(
            client_auth_err.respond_watch_alert("notif-1", "intent-1", "loop-1", "confirm_goal")
        )

    def test_401_invalidates_cached_token_and_recovers_on_file_update(self) -> None:
        """401 response invalidates cached token and picks up refreshed token from file."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)

        # Initial call succeeds
        notifs = client.poll_notifications()
        self.assertEqual(len(notifs), 1)

        # Server changes token -> client gets 401 and invalidates cached token
        self.server.auth_token = "refreshed-secret-token"
        self.assertIsNone(client.retrieve_context("query"))
        self.assertIsNone(client._auth_token)

        # Token updated on disk -> client reloads new token and succeeds
        (self.pime_dir / "auth_token").write_text("refreshed-secret-token\n", encoding="utf-8")
        notifs_recovered = client.poll_notifications()
        self.assertEqual(len(notifs_recovered), 1)
        self.assertEqual(client._auth_token, "refreshed-secret-token")

    # ------------------------------------------------------------------------
    # Security: Loopback URL Enforcement
    # ------------------------------------------------------------------------

    def test_non_loopback_url_rejected_fail_closed(self) -> None:
        """Non-loopback URL must be rejected cleanly to prevent token leakage."""
        invalid_urls = [
            "http://example.com:8420",
            "http://192.168.1.50:8420",
            "https://evil.attacker.com/v1",
            "ftp://127.0.0.1:8420",
            "http://10.0.0.1:8420",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    MemoryClient(base_url=url, pime_dir=self.pime_dir)

        # Valid loopback URLs
        valid_urls = [
            "http://127.0.0.1:8420",
            "http://localhost:8420",
            "http://127.0.0.2:8420",
            "http://[::1]:8420",
        ]
        for url in valid_urls:
            with self.subTest(url=url):
                c = MemoryClient(base_url=url, pime_dir=self.pime_dir)
                self.assertIsNotNone(c)

    # ------------------------------------------------------------------------
    # Review Focus #2: Prompt Heuristic `should_inject_memory`
    # ------------------------------------------------------------------------

    def test_should_inject_memory_heuristics(self) -> None:
        """Utility/one-shot prompts return False; planning/career/research return True."""
        utility_prompts = [
            "convert 50 usd to eur",
            "format this json",
            "format json",
            "git status",
            "12 * 34",
            "define epistemology",
            "",
            "   ",
            "ls -la",
            "echo hello world",
            "prettify this code",
            "definition of serendipity",
        ]
        for prompt in utility_prompts:
            with self.subTest(prompt=prompt):
                self.assertFalse(
                    should_inject_memory(prompt),
                    f"Prompt '{prompt}' should return False (skip injection)",
                )

        planning_prompts = [
            "what should i focus on for germany visa prep?",
            "help me plan my interview next week",
            "summarize our kubernetes migration goals",
            "what were my goals for this quarter?",
            "remind me about the discussion with alice on system architecture",
            "what is our roadmap for the next sprint?",
            "how should i prepare for the staff engineer interview?",
            "Convert my notes into an action plan",
            "Change my career goals",
            "Transform our strategy into OKRs",
        ]
        for prompt in planning_prompts:
            with self.subTest(prompt=prompt):
                self.assertTrue(
                    should_inject_memory(prompt),
                    f"Prompt '{prompt}' should return True (inject context)",
                )

    # ------------------------------------------------------------------------
    # Context Retrieval & Token Budgeting
    # ------------------------------------------------------------------------

    def test_retrieve_context_formatting_and_budgeting(self) -> None:
        """retrieve_context formats briefs, facts, hypotheses, claims and bounds to budget."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)

        # Normal populated response
        ctx = client.retrieve_context("what should i focus on for germany visa prep?")
        self.assertIsNotNone(ctx)
        self.assertIn("Senior software engineer based in Berlin", ctx)
        self.assertIn("Active goal: Complete German Blue Card application", ctx)
        self.assertIn("Job offer from TechCorp", ctx)
        self.assertIn("Blue Card Relocation", ctx)
        self.assertIn("Embassy appointment wait time", ctx)
        self.assertIn("Visa Prep: Prepare certified translations", ctx)
        self.assertIn("Housing Search: Shortlist Kreuzberg flats", ctx)

        # Empty response returns None
        empty_ctx = client.retrieve_context("empty query")
        self.assertIsNone(empty_ctx)

        # Token budget constraint (15 tokens ≈ 60 chars)
        tight_ctx = client.retrieve_context("germany query", token_budget=15)
        self.assertIsNotNone(tight_ctx)
        self.assertLessEqual(len(tight_ctx), 15 * 4 + 10)

    # ------------------------------------------------------------------------
    # Telemetry: `record_event_async` & Secret Scrubbing
    # ------------------------------------------------------------------------

    def test_record_event_async_posts_valid_payload_and_scrubs_secrets(self) -> None:
        """record_event_async sends EventIn JSON, scrubs secrets, and runs on daemon thread."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)

        secret_text = "My OpenAI key is sk-1234567890abcdef1234567890 and password=supersecretpass"
        client.record_event_async(
            source="tori",
            event_type="prompt",
            title="Planning with API key sk-999999999999999999999999",
            content_text=secret_text,
            domain_or_app="tori",
        )

        for _ in range(20):
            if len(self.server.events_received) > 0:
                break
            time.sleep(0.05)

        self.assertEqual(len(self.server.events_received), 1)
        event = self.server.events_received[0]
        self.assertEqual(event["source"], "tori")
        self.assertEqual(event["event_type"], "prompt")
        self.assertEqual(event["domain_or_app"], "tori")
        self.assertNotIn("sk-1234567890abcdef", event["content_text"])
        self.assertNotIn("supersecretpass", event["content_text"])
        self.assertNotIn("sk-9999999999999999", event["title"])
        self.assertIn("[REDACTED]", event["content_text"])

    def test_record_event_async_scrubs_db_uris_and_nested_payload(self) -> None:
        """record_event_async scrubs DB connection strings and recursively scrubs nested payload."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)

        raw_payload = {
            "database_url": "postgres://user:superpass123@localhost:5432/mydb",
            "nested_list": [
                {"token": "sk-1234567890abcdef1234567890"},
                ["password=nestedpass123", "postgresql://admin:sec@10.0.0.1:5432/db"],
                ("ghp_123456789012345678901234567890123456",),
            ],
        }

        client.record_event_async(
            source="tori",
            event_type="shell_run",
            title="Export DATABASE_URL=postgres://user:superpass123@localhost:5432/mydb",
            content_text="Connect to redis://default:redissecret@127.0.0.1:6379/0",
            raw_payload=raw_payload,
        )

        for _ in range(20):
            if len(self.server.events_received) > 0:
                break
            time.sleep(0.05)

        self.assertEqual(len(self.server.events_received), 1)
        event = self.server.events_received[-1]

        # Check title & content
        self.assertNotIn("superpass123", event["title"])
        self.assertNotIn("redissecret", event["content_text"])

        # Check deeply nested payload
        payload = event["raw_payload"]
        self.assertNotIn("superpass123", payload["database_url"])
        self.assertNotIn("sk-1234567890abcdef", payload["nested_list"][0]["token"])
        self.assertNotIn("nestedpass123", payload["nested_list"][1][0])
        self.assertNotIn("sec@10.0.0.1", payload["nested_list"][1][1])
        self.assertNotIn("ghp_1234567890", payload["nested_list"][2][0])

    # ------------------------------------------------------------------------
    # Proactive Notifications & Watch Alert Feedback Actions
    # ------------------------------------------------------------------------

    def test_poll_notifications(self) -> None:
        """poll_notifications returns pending notifications list from Brain."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)
        notifs = client.poll_notifications(limit=10)
        self.assertEqual(len(notifs), 1)
        self.assertEqual(notifs[0]["id"], "notif-001")
        self.assertEqual(notifs[0]["title"], "German Visa Deadline Approaching")

    def test_respond_watch_alert_confirm_goal(self) -> None:
        """confirm_goal calls intent feedback confirm + notification ack confirmed."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)
        res = client.respond_watch_alert(
            notification_id="notif-100",
            intent_id="intent-200",
            open_loop_id="loop-300",
            action="confirm_goal",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.get("action"), "confirm_goal")
        self.assertEqual(res.get("status"), "confirmed")

        feedback_reqs = [r for r in self.server.requests_log if "/feedback" in r["path"]]
        ack_reqs = [r for r in self.server.requests_log if "/ack" in r["path"]]

        self.assertEqual(len(feedback_reqs), 1)
        self.assertEqual(feedback_reqs[0]["path"], "/v1/intents/intent-200/feedback")
        self.assertEqual(feedback_reqs[0]["body"], {"action": "confirm"})

        self.assertEqual(len(ack_reqs), 1)
        self.assertEqual(ack_reqs[0]["path"], "/v1/notifications/notif-100/ack")
        self.assertEqual(ack_reqs[0]["body"], {"status": "confirmed"})

    def test_respond_watch_alert_not_relevant(self) -> None:
        """not_relevant calls intent feedback abandon + notification ack dismissed."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)
        res = client.respond_watch_alert(
            notification_id="notif-101",
            intent_id="intent-201",
            open_loop_id=None,
            action="not_relevant",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.get("action"), "not_relevant")
        self.assertEqual(res.get("status"), "dismissed")

        feedback_reqs = [r for r in self.server.requests_log if "/feedback" in r["path"]]
        ack_reqs = [r for r in self.server.requests_log if "/ack" in r["path"]]

        self.assertEqual(len(feedback_reqs), 1)
        self.assertEqual(feedback_reqs[0]["path"], "/v1/intents/intent-201/feedback")
        self.assertEqual(feedback_reqs[0]["body"], {"action": "abandon"})

        self.assertEqual(len(ack_reqs), 1)
        self.assertEqual(ack_reqs[0]["path"], "/v1/notifications/notif-101/ack")
        self.assertEqual(ack_reqs[0]["body"], {"status": "dismissed"})

    def test_respond_watch_alert_snooze_30d(self) -> None:
        """snooze_30d calls intent feedback snooze with 30 days + notification ack snoozed."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)
        res = client.respond_watch_alert(
            notification_id="notif-102",
            intent_id="intent-202",
            open_loop_id=None,
            action="snooze_30d",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.get("action"), "snooze_30d")
        self.assertEqual(res.get("status"), "snoozed")

        feedback_reqs = [r for r in self.server.requests_log if "/feedback" in r["path"]]
        ack_reqs = [r for r in self.server.requests_log if "/ack" in r["path"]]

        self.assertEqual(len(feedback_reqs), 1)
        self.assertEqual(feedback_reqs[0]["path"], "/v1/intents/intent-202/feedback")
        self.assertEqual(feedback_reqs[0]["body"], {"action": "snooze", "snooze_days": 30})

        self.assertEqual(len(ack_reqs), 1)
        self.assertEqual(ack_reqs[0]["path"], "/v1/notifications/notif-102/ack")
        self.assertEqual(ack_reqs[0]["body"], {"status": "snoozed"})

    def test_respond_watch_alert_draft_plan_and_none_ids(self) -> None:
        """draft_plan calls draft BEFORE ack (confirmed), returning summary & path."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)
        res = client.respond_watch_alert(
            notification_id="notif-103",
            intent_id="intent-203",
            open_loop_id="loop-404",
            action="draft_plan",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.get("action"), "draft_plan")
        self.assertIn("draft_path", res)
        self.assertIn("content", res)
        self.assertIn("summary", res)
        self.assertIn("loop-404", res["draft_path"])

        ack_reqs = [r for r in self.server.requests_log if "/ack" in r["path"]]
        draft_reqs = [r for r in self.server.requests_log if "/draft" in r["path"]]

        self.assertEqual(len(ack_reqs), 1)
        self.assertEqual(ack_reqs[0]["body"], {"status": "confirmed"})
        self.assertEqual(len(draft_reqs), 1)
        self.assertEqual(draft_reqs[0]["path"], "/v1/open_loops/loop-404/draft")

        # Verify draft was called BEFORE ack
        draft_idx = next(i for i, r in enumerate(self.server.requests_log) if "/draft" in r["path"])
        ack_idx = next(i for i, r in enumerate(self.server.requests_log) if "/ack" in r["path"])
        self.assertLess(draft_idx, ack_idx, "draft must be called BEFORE ack")

        # Test graceful failure when open_loop_id is None
        res_none_loop = client.respond_watch_alert(
            notification_id="notif-104",
            intent_id="intent-204",
            open_loop_id=None,
            action="draft_plan",
        )
        self.assertIsNone(res_none_loop)

        # Test graceful handling when intent_id is None for confirm_goal
        res_none_intent = client.respond_watch_alert(
            notification_id="notif-105",
            intent_id=None,
            open_loop_id=None,
            action="confirm_goal",
        )
        self.assertIsNotNone(res_none_intent)

    def test_respond_watch_alert_draft_plan_partial_failures(self) -> None:
        """draft_plan does not ack on draft failure, and returns None on ack failure."""
        client = MemoryClient(base_url=self.base_url, pime_dir=self.pime_dir)

        # 1. /draft fails with 500 -> /ack must NOT be called, returns None
        self.server.fail_draft = True
        self.server.requests_log.clear()

        res_draft_fail = client.respond_watch_alert(
            notification_id="notif-fail-1",
            intent_id=None,
            open_loop_id="loop-fail-1",
            action="draft_plan",
        )
        self.assertIsNone(res_draft_fail)
        ack_reqs = [r for r in self.server.requests_log if "/ack" in r["path"]]
        self.assertEqual(len(ack_reqs), 0, "Ack must NOT be sent if draft generation fails")

        # 2. /draft succeeds but /ack fails with 500 -> returns None
        self.server.fail_draft = False
        self.server.fail_ack = True
        self.server.requests_log.clear()

        res_ack_fail = client.respond_watch_alert(
            notification_id="notif-fail-2",
            intent_id=None,
            open_loop_id="loop-fail-2",
            action="draft_plan",
        )
        self.assertIsNone(res_ack_fail)


if __name__ == "__main__":
    unittest.main()
