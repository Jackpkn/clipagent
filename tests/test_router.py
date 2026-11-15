import json
import unittest

from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType
from clipagent.router import (
    DEFAULT_GEMINI_MODEL,
    IntentRouter,
    OllamaRouterBackend,
    RequestCancelledError,
    RuleBasedRouterBackend,
    VertexRouterBackend,
    consume_ollama_sse_stream,
    consume_vertex_sse_stream,
    extract_candidate_json_text,
    extract_partial_answer_stream,
    parse_route_decision,
)


class IntentRouterTests(unittest.TestCase):
    def test_parses_fenced_llm_json_and_downgrades_low_confidence_to_ignore(self) -> None:
        fenced = """```json
        {
          "intent": "answer",
          "confidence": 0.94,
          "reasoning": "User asked to explain Kubernetes.",
          "title": "Kubernetes Overview",
          "body": "Kubernetes automates deployment and scaling of containers."
        }
        ```"""
        decision = parse_route_decision(fenced)
        self.assertEqual(decision.intent, IntentType.ANSWER)
        self.assertEqual(decision.title, "Kubernetes Overview")

        low_conf_backend = lambda _prompt: json.dumps(
            {
                "intent": "todo_task",
                "confidence": 0.45,
                "reasoning": "Weak guess",
                "title": "Maybe a task",
            }
        )
        router = IntentRouter(
            backend=OllamaRouterBackend(transport=low_conf_backend),
            min_confidence=0.70,
        )
        event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=1,
                text="The weather in Mumbai is unusually pleasant this week.",
                frontmost_app="Safari",
            )
        )
        routed = router.route(event)
        self.assertEqual(routed.intent, IntentType.IGNORE)
        self.assertIn("below threshold", routed.reasoning)

    def test_rule_based_backend_classifies_answer_todo_calendar_reply_and_ignore(self) -> None:
        router = IntentRouter(backend=RuleBasedRouterBackend())

        ans_dec = router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=10,
                    text="User instruction: explain\n\n[Available Clipboard Context — use ONLY if relevant, ignore if unrelated]:\nSELECT * FROM users;",
                    frontmost_app="TablePlus",
                ),
                trigger_mode="inline_prompt",
            )
        )
        self.assertEqual(ans_dec.intent, IntentType.ANSWER)

        todo_dec = router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=11,
                    text="Remind me to renew staging SSL certificates tomorrow morning",
                    frontmost_app="Messages",
                )
            )
        )
        self.assertEqual(todo_dec.intent, IntentType.TODO_TASK)
        self.assertIn("renew staging SSL certificates", todo_dec.title)

        cal_dec = router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=12,
                    text="Let's schedule a 30 min architecture review meeting tomorrow at 4pm",
                    frontmost_app="WhatsApp",
                )
            )
        )
        self.assertEqual(cal_dec.intent, IntentType.CALENDAR_EVENT)

        reply_dec = router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=13,
                    text="User instruction: reply saying I will review it shortly",
                    frontmost_app="Slack",
                ),
                trigger_mode="inline_prompt",
            )
        )
        self.assertEqual(reply_dec.intent, IntentType.CHAT_REPLY)

        code_dec = router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=14,
                    text="def compute_margin(revenue: float, cost: float) -> float:\n    return (revenue - cost) / revenue",
                    frontmost_app="Cursor",
                )
            )
        )
        self.assertEqual(code_dec.intent, IntentType.IGNORE)

    def test_vertex_backend_defaults_to_gemini_4_argon_and_skips_thought_parts(self) -> None:
        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-4-argon")

        raw_vertex_response = {
            "modelVersion": "gemini-4-argon",
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "Let me analyze whether this is an answer or reminder..."},
                            {
                                "thought": False,
                                "text": json.dumps(
                                    {
                                        "intent": "answer",
                                        "confidence": 0.97,
                                        "reasoning": "Direct explanation requested.",
                                        "title": "B-Tree Index",
                                        "body": "A B-Tree index keeps keys sorted for O(log n) lookups.",
                                    }
                                ),
                            },
                        ]
                    }
                }
            ],
        }
        extracted = extract_candidate_json_text(raw_vertex_response)
        self.assertIn("B-Tree Index", extracted)
        self.assertNotIn("Let me analyze", extracted)

        seen_models: list[str] = []

        def fake_vertex_transport(_prompt: str, model: str) -> str:
            seen_models.append(model)
            return extracted

        vertex_router = IntentRouter(
            backend=VertexRouterBackend(
                project="aisre-509712",
                location="global",
                transport=fake_vertex_transport,
            )
        )
        dec = vertex_router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=50,
                    text="User instruction: explain B-Tree index",
                    frontmost_app="ClipAgent",
                ),
                trigger_mode="inline_prompt",
            )
        )
        self.assertEqual(seen_models, ["gemini-4-argon"])
        self.assertEqual(dec.intent, IntentType.ANSWER)
        self.assertEqual(dec.title, "B-Tree Index")

    def test_vertex_backend_retries_transient_timeout_and_succeeds(self) -> None:
        attempts = 0

        def flaky_transport(_prompt: str, _model: str) -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TimeoutError("transient read timeout on global endpoint")
            return json.dumps(
                {
                    "intent": "todo_task",
                    "confidence": 0.93,
                    "reasoning": "Explicit reconciliation reminder.",
                    "title": "Review Shopify reconciliation",
                }
            )

        router = IntentRouter(
            backend=VertexRouterBackend(
                transport=flaky_transport,
                max_retries=2,
                retry_delay=0.0,
            )
        )
        dec = router.route(
            EnrichedEvent(
                snapshot=ClipboardSnapshot(
                    change_count=51,
                    text="Remind me to review the Shopify reconciliation tomorrow at 10am",
                    frontmost_app="WhatsApp",
                )
            )
        )
        self.assertEqual(attempts, 2)
        self.assertEqual(dec.intent, IntentType.TODO_TASK)

    def test_sse_stream_parses_partial_answer_tokens_and_ignores_non_answer_intents(self) -> None:
        partial_json = '{"intent": "answer", "confidence": 0.96, "title": "B-Tree Index", "body": "B-Trees keep keys sorted\\nand balanced'
        preview = extract_partial_answer_stream(partial_json)
        self.assertEqual(preview, ("B-Tree Index", "B-Trees keep keys sorted\nand balanced"))

        non_answer_partial = '{"intent": "gmail_compose", "title": "Draft", "body": "Hey Chris'
        self.assertIsNone(extract_partial_answer_stream(non_answer_partial))

        sse_chunks = [
            b'data: {"candidates":[{"content":{"parts":[{"text":"{\\"intent\\":\\"answer\\",\\"confidence\\":0.95,"}]}}]}\n',
            b'\n',
            b'data: {"candidates":[{"content":{"parts":[{"text":"\\"title\\":\\"TCP Handshake\\",\\"body\\":\\"1. SYN\\\\n"}]}}]}\n',
            b'data: {"candidates":[{"content":{"parts":[{"text":"2. SYN-ACK\\\\n3. ACK\\"}"}]}}]}\n',
        ]
        streamed_events: list[tuple[str, str]] = []
        assembled = consume_vertex_sse_stream(
            sse_chunks,
            on_stream_preview=lambda t, b: streamed_events.append((t, b)),
            throttle_sec=0.0,
        )
        self.assertGreaterEqual(len(streamed_events), 2)
        self.assertEqual(streamed_events[0], ("TCP Handshake", "1. SYN\n"))
        self.assertEqual(streamed_events[-1], ("TCP Handshake", "1. SYN\n2. SYN-ACK\n3. ACK"))
        parsed = parse_route_decision(assembled)
        self.assertEqual(parsed.intent, IntentType.ANSWER)
        self.assertEqual(parsed.title, "TCP Handshake")
        self.assertEqual(parsed.body, "1. SYN\n2. SYN-ACK\n3. ACK")

        import threading

        cancel_ev = threading.Event()
        seen_before_cancel: list[str] = []

        def _preview_and_stop(_title: str, body: str) -> None:
            seen_before_cancel.append(body)
            cancel_ev.set()

        with self.assertRaises(RequestCancelledError):
            consume_vertex_sse_stream(
                sse_chunks,
                on_stream_preview=_preview_and_stop,
                cancel_event=cancel_ev,
                throttle_sec=0.0,
            )
        self.assertEqual(seen_before_cancel, ["1. SYN\n"])

    def test_ollama_sse_and_backend_live_streaming_with_cancellation(self) -> None:
        import threading
        from unittest.mock import patch

        ollama_chunks = [
            b'data: {"choices":[{"delta":{"content":"{\\"intent\\":\\"answer\\",\\"confidence\\":0.94,"}}]}\n',
            b'data: {"choices":[{"delta":{"content":"\\"title\\":\\"Local Model\\",\\"body\\":\\"Hello "}}]}\n',
            b'data: {"choices":[{"delta":{"content":"from Gemma 4!\\"}"}}]}\n',
            b'data: [DONE]\n',
        ]
        previews: list[tuple[str, str]] = []
        assembled = consume_ollama_sse_stream(
            ollama_chunks,
            on_stream_preview=lambda t, b: previews.append((t, b)),
            throttle_sec=0.0,
        )
        self.assertEqual(previews[0], ("Local Model", "Hello"))
        self.assertEqual(previews[-1], ("Local Model", "Hello from Gemma 4!"))
        parsed = parse_route_decision(assembled)
        self.assertEqual(parsed.intent, IntentType.ANSWER)
        self.assertEqual(parsed.body, "Hello from Gemma 4!")

        # Also verify OllamaRouterBackend.classify sends stream=True when on_stream_preview is provided
        captured_payloads: list[dict[str, object]] = []

        class _FakeHTTPResp:
            def __init__(self, lines: list[bytes], non_stream_body: bytes = b"") -> None:
                self._lines = lines
                self._non_stream_body = non_stream_body

            def read(self) -> bytes:
                return self._non_stream_body

            def __iter__(self):
                return iter(self._lines)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def _fake_urlopen(req, timeout=0):
            body_obj = json.loads(req.data.decode("utf-8"))
            captured_payloads.append(body_obj)
            if not body_obj.get("stream"):
                payload = json.dumps(
                    {"choices": [{"message": {"content": '{"intent":"answer","confidence":0.9,"title":"NonStream","body":"OK"}'}}]}
                ).encode("utf-8")
                return _FakeHTTPResp([], non_stream_body=payload)
            return _FakeHTTPResp(ollama_chunks)

        backend_previews: list[tuple[str, str]] = []
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            ollama_backend = OllamaRouterBackend(model="gemma4:26b")
            router = IntentRouter(backend=ollama_backend)
            dec = router.route(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(
                        change_count=77,
                        text="User instruction: say hi from local Ollama",
                        frontmost_app="Tori",
                    ),
                    trigger_mode="inline_prompt",
                ),
                on_stream_preview=lambda t, b: backend_previews.append((t, b)),
            )
            non_stream_raw = ollama_backend._default_transport("ping")
        self.assertTrue(captured_payloads[0]["stream"])
        self.assertFalse(captured_payloads[1]["stream"])
        self.assertIn("NonStream", non_stream_raw)
        self.assertEqual(dec.title, "Local Model")
        self.assertEqual(dec.body, "Hello from Gemma 4!")
        self.assertGreaterEqual(len(backend_previews), 1)

        cancel_ev = threading.Event()
        cancel_ev.set()
        with self.assertRaises(RequestCancelledError):
            consume_ollama_sse_stream(ollama_chunks, cancel_event=cancel_ev)

    def test_ollama_backend_auto_resolves_installed_model_on_404(self) -> None:
        from unittest.mock import patch
        import io
        import urllib.error

        seen_models: list[str] = []

        class _FakeResp:
            def __init__(self, body: bytes) -> None:
                self._body = body

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def _fake_urlopen(req, timeout=0):
            url = req.full_url
            if url.endswith("/api/tags"):
                payload = json.dumps(
                    {
                        "models": [
                            {"name": "nomic-embed-text:latest"},
                            {"name": "gemma4:latest"},
                        ]
                    }
                ).encode("utf-8")
                return _FakeResp(payload)

            body = json.loads(req.data.decode("utf-8"))
            seen_models.append(body["model"])
            if body["model"] == "gemma4:26b":
                raise urllib.error.HTTPError(
                    url,
                    404,
                    "Not Found",
                    {},
                    io.BytesIO(b'{"error":"model not found"}'),
                )
            ok = json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": '{"intent":"answer","confidence":0.9,"title":"Resolved","body":"OK"}'
                            }
                        }
                    ]
                }
            ).encode("utf-8")
            return _FakeResp(ok)

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            backend = OllamaRouterBackend()
            dec = IntentRouter(backend=backend).route(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=88, text="say hi", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )

        self.assertEqual(seen_models, ["gemma4:26b", "gemma4:latest"])
        self.assertEqual(backend._model, "gemma4:latest")
        self.assertEqual(dec.title, "Resolved")

    def test_router_gates_google_search_local_files_and_streams_body_first(self) -> None:
        from unittest.mock import patch
        from clipagent.router import (
            ROUTER_SYSTEM_PROMPT,
            _should_enable_google_search,
            format_router_prompt,
        )

        # Prompt schema puts answer title & body before summary/confidence/reasoning for faster streaming
        self.assertLess(ROUTER_SYSTEM_PROMPT.index('"title"'), ROUTER_SYSTEM_PROMPT.index('"confidence"'))
        self.assertLess(ROUTER_SYSTEM_PROMPT.index('"body"'), ROUTER_SYSTEM_PROMPT.index('"summary"'))
        self.assertLess(ROUTER_SYSTEM_PROMPT.index('"summary"'), ROUTER_SYSTEM_PROMPT.index('"confidence"'))

        # General coding/action prompts do NOT enable slow unstructured googleSearch
        self.assertFalse(
            _should_enable_google_search(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=1, text="User instruction: explain closures in python", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        )
        self.assertFalse(
            _should_enable_google_search(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=2, text="User instruction: remind me to buy milk today at 6pm", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        )
        # Live/external fact queries DO enable googleSearch
        self.assertTrue(
            _should_enable_google_search(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=3, text="User instruction: what is the latest bitcoin price today?", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        )
        self.assertTrue(
            _should_enable_google_search(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=4, text="User instruction: what time is it in Tokyo?", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        )

        # Unrelated inline prompts skip scanning & injecting 180 local file paths
        with patch("clipagent.router.list_recent_local_files", side_effect=AssertionError("should not scan local files")):
            general_prompt = format_router_prompt(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=5, text="User instruction: explain Python GIL", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        self.assertNotIn("Available Local Files", general_prompt)

        from pathlib import Path

        with patch("clipagent.router.list_recent_local_files", return_value=[Path("/tmp/Q4_invoice.pdf")]):
            file_prompt = format_router_prompt(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=6, text="User instruction: attach Q4 invoice and email Alex", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        self.assertIn("Available Local Files", file_prompt)
        self.assertIn("/tmp/Q4_invoice.pdf", file_prompt)

    def test_vertex_backend_fails_over_from_stalled_argon_to_25_flash(self) -> None:
        import io
        import urllib.error
        from unittest.mock import patch

        seen_calls: list[tuple[str | None, dict]] = []

        def _fake_send_timeout(body_bytes: bytes, **kwargs):
            model_ov = kwargs.get("model_override")
            payload = json.loads(body_bytes.decode("utf-8"))
            seen_calls.append((model_ov, payload))
            if model_ov is None:
                raise TimeoutError("The read operation timed out")
            return json.dumps(
                {
                    "intent": "answer",
                    "title": "Flash Failover",
                    "body": "Handled cleanly via Vertex fallback.",
                    "confidence": 0.95,
                    "reasoning": "Argon timed out, failed over immediately.",
                }
            )

        vb = VertexRouterBackend(max_retries=1, retry_delay=0.0)
        with patch.object(vb, "_send_body_bytes", side_effect=_fake_send_timeout):
            dec = IntentRouter(backend=vb).route(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=9, text="User instruction: explain mutex", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        self.assertEqual([m for m, _ in seen_calls], [None, "gemini-2.5-flash"])
        self.assertEqual(seen_calls[0][1]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "LOW"})
        self.assertEqual(seen_calls[1][1]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})
        self.assertEqual(dec.title, "Flash Failover")

        # Instant HTTP 503 still retries argon once before failing over
        http_calls: list[str | None] = []

        def _fake_send_503(body_bytes: bytes, **kwargs):
            model_ov = kwargs.get("model_override")
            http_calls.append(model_ov)
            if model_ov is None:
                raise urllib.error.HTTPError(
                    url="https://aiplatform.googleapis.com",
                    code=503,
                    msg="Service Unavailable",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=io.BytesIO(b"{}"),
                )
            return json.dumps(
                {
                    "intent": "answer",
                    "title": "Recovered 503",
                    "body": "OK",
                    "confidence": 0.95,
                }
            )

        with patch.object(vb, "_send_body_bytes", side_effect=_fake_send_503):
            dec2 = IntentRouter(backend=vb).route(
                EnrichedEvent(
                    snapshot=ClipboardSnapshot(change_count=10, text="User instruction: explain mutex", frontmost_app="Tori"),
                    trigger_mode="inline_prompt",
                )
            )
        self.assertEqual(http_calls, [None, None, "gemini-2.5-flash"])
        self.assertEqual(dec2.title, "Recovered 503")


if __name__ == "__main__":
    unittest.main()
