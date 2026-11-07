import json
import unittest

from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType
from clipagent.router import (
    DEFAULT_GEMINI_MODEL,
    IntentRouter,
    OllamaRouterBackend,
    RuleBasedRouterBackend,
    VertexRouterBackend,
    extract_candidate_json_text,
    parse_route_decision,
)


class IntentRouterTests(unittest.TestCase):
    def test_parses_fenced_llm_json_and_downgrades_low_confidence_to_ignore(self) -> None:
        fenced = """```json
        {
          "intent": "email_draft",
          "confidence": 0.92,
          "reasoning": "Direct follow-up request with recipient email.",
          "recipient": "priya@acme.io",
          "subject": "Re: Q4 Hiring Plan",
          "body": "Hi Priya,\\n\\nSharing the updated Q4 hiring plan shortly.\\n\\nBest,"
        }
        ```"""
        decision = parse_route_decision(fenced)
        self.assertEqual(decision.intent, IntentType.EMAIL_DRAFT)
        self.assertEqual(decision.recipient, "priya@acme.io")

        # Low-confidence model guess must be suppressed by router threshold
        low_conf_backend = lambda _prompt: json.dumps(
            {
                "intent": "todo_task",
                "confidence": 0.51,
                "reasoning": "Weak guess",
                "title": "Maybe a task",
            }
        )
        router = IntentRouter(
            backend=OllamaRouterBackend(transport=low_conf_backend),
            min_confidence=0.75,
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

    def test_ollama_backend_includes_screenpipe_context_in_prompt(self) -> None:
        captured_prompts: list[str] = []

        def fake_transport(prompt: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "intent": "email_draft",
                    "confidence": 0.94,
                    "reasoning": "Screenpipe shows Rahul's email address in Slack header.",
                    "recipient": "rahul@acme.io",
                    "subject": "Q4 Pricing Deck",
                    "body": "Hi Rahul, attached is the Q4 pricing deck.",
                }
            )

        router = IntentRouter(backend=OllamaRouterBackend(transport=fake_transport))
        event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=5,
                text="Can you send him the Q4 pricing deck today?",
                frontmost_app="Slack",
            ),
            screen_context="[Slack | #sales] Rahul Verma <rahul@acme.io>",
        )
        decision = router.route(event)
        self.assertEqual(decision.intent, IntentType.EMAIL_DRAFT)
        self.assertEqual(decision.recipient, "rahul@acme.io")
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("rahul@acme.io", captured_prompts[0])
        self.assertIn("Slack", captured_prompts[0])

    def test_rule_based_backend_classifies_email_todo_calendar_and_code_noise(self) -> None:
        router = IntentRouter(backend=RuleBasedRouterBackend())

        email_event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=10,
                text="Hi Pawan, please email the signed NDA to legal@acme.io by Friday.",
                frontmost_app="Slack",
            )
        )
        email_dec = router.route(email_event)
        self.assertEqual(email_dec.intent, IntentType.EMAIL_DRAFT)
        self.assertEqual(email_dec.recipient, "legal@acme.io")
        self.assertTrue(email_dec.subject)
        self.assertTrue(email_dec.body)

        todo_event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=11,
                text="Remind me to renew staging SSL certificates tomorrow morning",
                frontmost_app="Messages",
            )
        )
        todo_dec = router.route(todo_event)
        self.assertEqual(todo_dec.intent, IntentType.TODO_TASK)
        self.assertIn("renew staging SSL certificates", todo_dec.title)

        cal_event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=12,
                text="Let's schedule a 30 min architecture review meeting tomorrow at 4pm",
                frontmost_app="WhatsApp",
            )
        )
        cal_dec = router.route(cal_event)
        self.assertEqual(cal_dec.intent, IntentType.CALENDAR_EVENT)

        code_event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=13,
                text="def compute_margin(revenue: float, cost: float) -> float:\n    return (revenue - cost) / revenue",
                frontmost_app="Cursor",
            )
        )
        code_dec = router.route(code_event)
        self.assertEqual(code_dec.intent, IntentType.IGNORE)

    def test_vertex_backend_defaults_to_gemini_4_argon_and_skips_thought_parts(self) -> None:
        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-4-argon")

        raw_vertex_response = {
            "modelVersion": "gemini-4-argon",
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "Let me analyze whether this is an email or todo..."},
                            {
                                "thought": False,
                                "text": json.dumps(
                                    {
                                        "intent": "email_draft",
                                        "confidence": 0.96,
                                        "reasoning": "User copied a client invoice request.",
                                        "recipient": "billing@acme.io",
                                        "subject": "Re: October Invoice",
                                        "body": "Hi team, sharing the October invoice shortly.",
                                    }
                                ),
                            },
                        ]
                    }
                }
            ],
        }
        extracted = extract_candidate_json_text(raw_vertex_response)
        self.assertIn("billing@acme.io", extracted)
        self.assertNotIn("Let me analyze", extracted)

        seen_models: list[str] = []

        def fake_vertex_transport(prompt: str, model: str) -> str:
            seen_models.append(model)
            return extracted

        vertex_router = IntentRouter(
            backend=VertexRouterBackend(
                project="aisre-509712",
                location="global",
                transport=fake_vertex_transport,
            )
        )
        event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=50,
                text="Please email the October invoice to billing@acme.io",
                frontmost_app="Slack",
            )
        )
        dec = vertex_router.route(event)
        self.assertEqual(seen_models, ["gemini-4-argon"])
        self.assertEqual(dec.intent, IntentType.EMAIL_DRAFT)
        self.assertEqual(dec.recipient, "billing@acme.io")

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
                    "title": "Review Aloha Bites Shopify reconciliation",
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
                    text="Remind me to review the Aloha Bites Shopify reconciliation tomorrow at 10am",
                    frontmost_app="WhatsApp",
                )
            )
        )
        self.assertEqual(attempts, 2)
        self.assertEqual(dec.intent, IntentType.TODO_TASK)


if __name__ == "__main__":
    unittest.main()

