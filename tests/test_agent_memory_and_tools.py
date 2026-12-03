from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from clipagent.actions import ActionExecutor
from clipagent.agent_loop import ToriAgentLoop
from clipagent.chrome_history import _dt_to_chrome_time, read_chrome_history, sanitize_browser_url
from clipagent.context import format_cursor_context
from clipagent.file_tools import tool_edit_file, tool_find_files, tool_list_files, tool_read_file, tool_write_file
from clipagent.integrations import build_apple_note_script, build_imessage_url
from clipagent.local_memory import LocalMemoryStore
from clipagent.memory_client import MemoryClient


class ChromeHistoryReaderTests(unittest.TestCase):
    def test_sanitize_blocks_private_and_extracts_search(self) -> None:
        self.assertIsNone(sanitize_browser_url("https://mail.google.com/mail/u/0/#inbox"))
        self.assertIsNone(sanitize_browser_url("https://hdfcbank.com/netbanking"))
        self.assertIsNone(sanitize_browser_url("http://127.0.0.1:8420/v1/health"))
        self.assertIsNone(sanitize_browser_url("chrome://settings"))

        res = sanitize_browser_url("https://www.google.com/search?q=gold+etf+crash&utm_source=x&token=secret123")
        self.assertIsNotNone(res)
        clean_url, domain, engine, query = res or ("", "", None, None)
        self.assertEqual(domain, "google.com")
        self.assertEqual(engine, "google")
        self.assertEqual(query, "gold etf crash")
        self.assertNotIn("secret123", clean_url)
        self.assertNotIn("utm_source", clean_url)

    def test_reads_chrome_sqlite_copy_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "History"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER)"
            )
            now_us = _dt_to_chrome_time(datetime.now(timezone.utc))
            conn.executemany(
                "INSERT INTO urls (url, title, visit_count, last_visit_time) VALUES (?, ?, ?, ?)",
                [
                    ("https://www.cnbctv18.com/gold-crash", "Gold price crash on MCX", 3, now_us),
                    ("https://mail.google.com/mail/u/0", "Gmail Inbox", 9, now_us - 10),
                    ("https://www.google.com/search?q=nifty+bank+kyo+gira", "nifty bank kyo gira - Google Search", 1, now_us - 20),
                ],
            )
            conn.commit()
            conn.close()

            rows = read_chrome_history(hours=24, limit=10, history_paths=[db_path])
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["domain"], "cnbctv18.com")
            self.assertEqual(rows[1]["source"], "browser_search")
            self.assertEqual(rows[1]["search_query"], "nifty bank kyo gira")


class LocalMemoryAndFileToolsTests(unittest.TestCase):
    def test_local_memory_progressive_l0_fts_and_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = LocalMemoryStore(db_path=Path(td) / "memory.db")
            store.save_memory("I am building FinAgent using Vertex Express API key AQ.Ab8SecretShouldBeScrubbed1234567890")
            store.record_feedback(
                "Stop using official Gemini endpoint",
                learned_rule="Always call aiplatform.googleapis.com with Vertex Express API key",
            )
            store.record_conversation_turn(
                "Why did gold crash?",
                "MCX gold dropped 11% due to hawkish Fed rate-hike bets.",
                tools_used=["web_search"],
            )

            l0 = store.render_l0_core_block()
            self.assertIn("Always call aiplatform.googleapis.com", l0)
            self.assertIn("FinAgent", l0)
            self.assertNotIn("AQ.Ab8SecretShouldBeScrubbed", l0)
            self.assertIn("[REDACTED]", l0)
            self.assertIn("1 saved past conversations", l0)

            hits = store.search_memories("FinAgent")
            self.assertEqual(len(hits), 1)
            chats = store.search_conversations("gold crash")
            self.assertEqual(len(chats), 1)
            self.assertIn("MCX gold dropped 11%", chats[0]["assistant_text"])

            # Multilingual Unicode recall (Devanagari, Japanese, Arabic) without hardcoded language rules
            store.save_memory("मेरा पसंदीदा शहर जयपुर है")
            store.save_memory("日経平均株価の分析メモ")
            self.assertEqual(len(store.search_memories("जयपुर")), 1)
            self.assertEqual(len(store.search_memories("株価")), 1)

    def test_file_tools_create_edit_read_and_block_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            w = tool_write_file("notes/todo.md", "# Plan\n- Ship agent loop\n", default_base=base, state_dir=base / ".state")
            self.assertTrue(w["ok"])
            self.assertEqual(w["status"], "created")

            e = tool_edit_file(
                "notes/todo.md",
                "- Ship agent loop",
                "- Ship native Vertex agent loop",
                default_base=base,
                state_dir=base / ".state",
            )
            self.assertTrue(e["ok"])
            self.assertTrue(Path(e["backup_path"]).is_file())

            r = tool_read_file("notes/todo.md", default_base=base)
            self.assertTrue(r["ok"])
            self.assertIn("Ship native Vertex agent loop", r["content"])

            ls = tool_list_files("notes", default_base=base)
            self.assertTrue(ls["ok"])
            self.assertEqual(ls["count"], 1)

            blocked_env = tool_write_file(".env", "SECRET=1", default_base=base)
            self.assertFalse(blocked_env["ok"])
            blocked_etc = tool_read_file("/etc/hosts", default_base=base)
            self.assertFalse(blocked_etc["ok"])

            # Spotlight find_files + secret exclusion + cursor context formatting + Notes/Messages helpers
            (base / "2025_tax_return.pdf").write_text("tax", encoding="utf-8")
            (base / ".env").write_text("SECRET=1", encoding="utf-8")
            found = tool_find_files(
                "tax return",
                directory=str(base),
                runner=lambda cmd: (0, f"{base / '2025_tax_return.pdf'}\n{base / '.env'}\n"),
            )
            self.assertTrue(found["ok"])
            self.assertEqual([f["name"] for f in found["files"]], ["2025_tax_return.pdf"])

            ctx_txt = format_cursor_context(
                {"app": "Google Chrome", "window_title": "X", "role": "AXLink", "element_text": "Alex Rivera"}
            )
            self.assertIn("Alex Rivera", ctx_txt)
            self.assertEqual(format_cursor_context({"blocked": True, "app": "1Password"}), "")
            self.assertIn('tell application "Notes"', build_apple_note_script(title="Tax", body="Done"))
            self.assertIn("sms:Mom", build_imessage_url(recipient="Mom", body="On my way"))


class NativeAgentLoopTests(unittest.TestCase):
    def test_agent_loop_preserves_thought_signature_creates_file_and_learns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            local_store = LocalMemoryStore(db_path=base / "memory.db")
            mem_client = MemoryClient(
                base_url="http://127.0.0.1:19999",
                connect_timeout=0.02,
                read_timeout=0.05,
                local_store=local_store,
            )
            exe = ActionExecutor(state_dir=base / ".state", macos_integrations=False)

            captured_payloads: list[dict] = []

            def fake_vertex(payload: dict) -> dict:
                captured_payloads.append(payload)
                if len(captured_payloads) == 1:
                    return {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": "memory_save",
                                                "args": {
                                                    "fact": "User owns FinAgent repo using Vertex Express key",
                                                    "category": "semantic",
                                                },
                                            },
                                            "thoughtSignature": "sig-vertex-test-123",
                                        },
                                        {
                                            "functionCall": {
                                                "name": "write_file",
                                                "args": {
                                                    "path": "hello.txt",
                                                    "content": "created by Tori",
                                                },
                                            }
                                        },
                                    ],
                                }
                            }
                        ]
                    }
                return {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "Saved to memory and created hello.txt!"},
                                ],
                            }
                        }
                    ]
                }

            loop = ToriAgentLoop(
                memory_client=mem_client,
                executor=exe,
                api_key="AQ.test",
                workspace_dir=base,
                state_dir=base / ".state",
                transport=fake_vertex,
            )
            res = loop.run("I have FinAgent using Vertex key, remember it and create hello.txt")

            self.assertEqual(res.tools_used, ["memory_save", "write_file"])
            self.assertIn("created hello.txt", res.answer_text)
            self.assertEqual((base / "hello.txt").read_text(encoding="utf-8"), "created by Tori")
            # Verify thoughtSignature was preserved in round 2!
            round2_model_parts = captured_payloads[1]["contents"][1]["parts"]
            self.assertEqual(round2_model_parts[0].get("thoughtSignature"), "sig-vertex-test-123")
            # Verify immediate online learning is visible in L0 block right away!
            self.assertIn("FinAgent", local_store.render_l0_core_block())

    def test_agent_loop_works_with_vertex_express_api_key_without_adc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            local_store = LocalMemoryStore(db_path=base / "memory.db")
            mem_client = MemoryClient(
                base_url="http://127.0.0.1:19999",
                connect_timeout=0.02,
                read_timeout=0.05,
                local_store=local_store,
            )
            exe = ActionExecutor(state_dir=base / ".state", macos_integrations=False)

            seen_requests: list[tuple[str, dict[str, str]]] = []

            class _Resp:
                def __init__(self, body: dict) -> None:
                    self._b = json.dumps(body).encode("utf-8")

                def read(self) -> bytes:
                    return self._b

                def __enter__(self) -> _Resp:
                    return self

                def __exit__(self, *args: object) -> None:
                    return None

            def fake_urlopen(req, timeout=28.0):
                seen_requests.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
                return _Resp({"candidates": [{"content": {"parts": [{"text": "vertex express ok"}]}}]})

            loop = ToriAgentLoop(
                memory_client=mem_client,
                executor=exe,
                backend_name="vertex",
                model="gemini-2.5-flash",
                api_key="AQ.ExpressKey12345",
                workspace_dir=base,
            )
            with patch("clipagent.agent_loop.has_vertex_adc_file", return_value=False), patch(
                "urllib.request.urlopen", side_effect=fake_urlopen
            ):
                res = loop.run("hello")

            self.assertEqual(res.answer_text, "vertex express ok")
            self.assertEqual(len(seen_requests), 1)
            url, hdrs = seen_requests[0]
            self.assertEqual(
                url,
                "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash:generateContent",
            )
            self.assertEqual(hdrs.get("x-goog-api-key"), "AQ.ExpressKey12345")

    def test_agent_loop_works_with_standard_gemini_api_key_without_adc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            local_store = LocalMemoryStore(db_path=base / "memory.db")
            mem_client = MemoryClient(
                base_url="http://127.0.0.1:19999",
                connect_timeout=0.02,
                read_timeout=0.05,
                local_store=local_store,
            )
            exe = ActionExecutor(state_dir=base / ".state", macos_integrations=False)

            seen_requests: list[tuple[str, dict[str, str]]] = []

            class _Resp:
                def __init__(self, body: dict) -> None:
                    self._b = json.dumps(body).encode("utf-8")

                def read(self) -> bytes:
                    return self._b

                def __enter__(self) -> _Resp:
                    return self

                def __exit__(self, *args: object) -> None:
                    return None

            def fake_urlopen(req, timeout=28.0):
                seen_requests.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
                return _Resp({"candidates": [{"content": {"parts": [{"text": "gemini key ok"}]}}]})

            loop = ToriAgentLoop(
                memory_client=mem_client,
                executor=exe,
                backend_name="gemini",
                model="gemini-2.5-flash",
                api_key="AIzaSyFakeStudioKey12345",
                workspace_dir=base,
            )
            with patch("clipagent.agent_loop.has_vertex_adc_file", return_value=False), patch(
                "urllib.request.urlopen", side_effect=fake_urlopen
            ):
                res = loop.run("hello")

            self.assertEqual(res.answer_text, "gemini key ok")
            self.assertEqual(len(seen_requests), 1)
            url, hdrs = seen_requests[0]
            self.assertEqual(
                url,
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            )
            self.assertEqual(hdrs.get("x-goog-api-key"), "AIzaSyFakeStudioKey12345")


if __name__ == "__main__":
    unittest.main()
