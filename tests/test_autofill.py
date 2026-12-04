from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest

from clipagent.local_memory import LocalMemoryStore
from clipagent.router import IntentRouter, RuleBasedRouterBackend
from clipagent.settings import load_user_settings, save_user_settings
from clipagent.autofill import (
    AutofillStore,
    extract_url_host,
    is_sensitive_field,
    is_sensitive_value,
    resolve_canonical_field_key,
    run_smart_autofill,
)


class AutofillSettingsAndVaultTests(unittest.TestCase):
    def test_settings_persists_autofill_flags_and_separate_muted_apps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            defaults = load_user_settings(state_dir)
            self.assertTrue(defaults["autofill_enabled"])
            self.assertTrue(defaults["autofill_learn_prompts"])
            self.assertEqual(defaults["autofill_muted_apps"], [])
            self.assertEqual(defaults["ignored_apps"], [])

            updated = save_user_settings(
                state_dir,
                autofill_enabled=False,
                autofill_learn_prompts=False,
                mute_autofill_app="Slack",
            )
            self.assertFalse(updated["autofill_enabled"])
            self.assertFalse(updated["autofill_learn_prompts"])
            self.assertEqual(updated["autofill_muted_apps"], ["Slack"])
            self.assertEqual(updated["ignored_apps"], [])

            save_user_settings(state_dir, mute_autofill_app="Notion", ignore_app="Terminal")
            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["autofill_muted_apps"], ["Notion", "Slack"])
            self.assertEqual(reloaded["ignored_apps"], ["Terminal"])

            save_user_settings(state_dir, unmute_autofill_app="slack")
            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["autofill_muted_apps"], ["Notion"])
            self.assertEqual(reloaded["ignored_apps"], ["Terminal"])

            save_user_settings(state_dir, clear_autofill_muted_apps=True)
            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["autofill_muted_apps"], [])
            self.assertEqual(reloaded["ignored_apps"], ["Terminal"])

    def test_vault_crud_multi_value_and_domain_lru(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            store = AutofillStore(db_path=db_path)

            personal = store.add_or_update(
                "email",
                "pawan@personal.dev",
                label="Email",
                profile="personal",
            )
            work = store.add_or_update(
                "email",
                "pawan@work.io",
                label="Work Email",
                profile="work",
                domain_hints=["work.io"],
            )
            self.assertNotEqual(personal["id"], work["id"])

            # Re-adding the same (field_key, profile, normalized_value) updates in place.
            updated_personal = store.add_or_update(
                "email",
                "PAWAN@personal.dev",
                label="Personal Email",
                aliases=["primary email"],
                profile="personal",
            )
            self.assertEqual(updated_personal["id"], personal["id"])
            all_rows = store.list_entries()
            self.assertEqual(len(all_rows), 2)

            # Domain LRU caps at 12 and skips private windows.
            for idx in range(15):
                ok = store.record_use(personal["id"], domain_hint=f"site{idx}.example.com", is_private=False)
                self.assertTrue(ok)
            store.record_use(personal["id"], domain_hint="secret.incognito.com", is_private=True)

            refreshed = [r for r in store.list_entries() if r["id"] == personal["id"]][0]
            self.assertEqual(refreshed["use_count"], 16)
            self.assertEqual(len(refreshed["domain_hints"]), 12)
            self.assertNotIn("secret.incognito.com", refreshed["domain_hints"])
            self.assertIn("site14.example.com", refreshed["domain_hints"])
            self.assertNotIn("site0.example.com", refreshed["domain_hints"])

            self.assertTrue(store.delete_entry(work["id"]))
            self.assertEqual(len(store.list_entries()), 1)
            removed_count = store.delete_by_key("email", profile="personal")
            self.assertEqual(removed_count, 1)
            self.assertEqual(store.list_entries(), [])

    def test_matcher_canonical_unicode_punctuation_and_domain_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("email", "pawan@personal.dev", label="Email", profile="personal")
            store.add_or_update(
                "email",
                "pawan@work.io",
                label="Email",
                profile="work",
                domain_hints=["work.io"],
            )
            store.add_or_update(
                "custom_hindi_city",
                "मुम्बई",
                label="शहर (Primary)",
                aliases=["घर का पता", "Work (Primary)* OR NOT"],
                profile="personal",
            )

            # Domain matching floats work email to #1 and returns both profiles.
            matches = store.match_field(
                {
                    "placeholder": "Enter your email address",
                    "dom_id": "user_email",
                    "url": "https://app.work.io/signup?token=abc",
                    "app": "Safari",
                }
            )
            self.assertEqual(extract_url_host("https://app.work.io/signup?token=abc"), "app.work.io")
            self.assertEqual(len(matches), 2)
            self.assertEqual(matches[0]["value"], "pawan@work.io")
            self.assertEqual(matches[0]["profile"], "work")
            self.assertEqual(matches[1]["value"], "pawan@personal.dev")
            self.assertEqual(matches[1]["profile"], "personal")

            # Unicode + FTS5-hostile punctuation matches safely without SQL errors.
            hindi_matches = store.match_field(
                {
                    "linked_label": 'शहर "Work (Primary)* OR NOT"',
                    "app": "Google Chrome",
                }
            )
            self.assertTrue(hindi_matches)
            self.assertEqual(hindi_matches[0]["value"], "मुम्बई")

            # Blank field signals return no suggestions.
            self.assertEqual(store.match_field({"app": "Safari", "role": "AXTextField"}), [])

    def test_security_rejects_passwords_otps_luhn_cards_and_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("email", "pawan@personal.dev", label="Email")

            sensitive_contexts = [
                {"role": "AXSecureTextField", "placeholder": "Email"},
                {"subrole": "AXSecureTextField", "title": "Account"},
                {"placeholder": "Enter Password", "dom_id": "pwd"},
                {"linked_label": "6-digit OTP verification code"},
                {"placeholder": "Card CVV"},
                {"dom_id": "cc-number", "placeholder": "Card Number"},
                {"title": "Social Security Number (SSN)"},
                {"placeholder": "OpenAI API Key"},
                {"window_title": "Signup - Private Browsing", "placeholder": "Email"},
                {"window_title": "Checkout - Incognito", "placeholder": "Email"},
            ]
            for ctx in sensitive_contexts:
                self.assertTrue(is_sensitive_field(ctx), f"Expected sensitive: {ctx}")
                self.assertEqual(store.match_field(ctx), [], f"Should never suggest for {ctx}")
                self.assertIsNone(store.evaluate_blur_learning(ctx, "pawan@new.dev"))

            sensitive_values = [
                "4532-0151-1283-0366",  # Valid Luhn 16-digit Visa test number
                "sk-proj-abcdefghijklmnopqrstuvwxyz123456",
                "ghp_abcdefghijklmnopqrstuvwxyz123456",
                "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            ]
            for secret in sensitive_values:
                self.assertTrue(is_sensitive_value(secret), f"Expected sensitive value: {secret}")
                with self.assertRaises(ValueError):
                    store.add_or_update("email", secret)
                self.assertIsNone(
                    store.evaluate_blur_learning({"placeholder": "Email"}, secret)
                )

    def test_blur_learning_canonical_only_and_dismissals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            self.assertEqual(resolve_canonical_field_key({"placeholder": "GitHub profile URL"}), "github_url")
            self.assertEqual(resolve_canonical_field_key({"placeholder": "Email Subject"}), "")
            self.assertEqual(resolve_canonical_field_key({"linked_label": "Issue Title"}), "")

            # Non-canonical fields never trigger blur learning.
            self.assertIsNone(
                store.evaluate_blur_learning({"placeholder": "Email Subject"}, "Quarterly roadmap update")
            )
            self.assertIsNone(
                store.evaluate_blur_learning({"linked_label": "Issue Title"}, "Fix autofill race condition")
            )
            # Multiline fields never trigger blur learning.
            self.assertIsNone(
                store.evaluate_blur_learning(
                    {"placeholder": "Bio", "is_multiline": True},
                    "I build macOS AI tools.",
                )
            )

            # Canonical unseen field triggers a learn prompt.
            prompt = store.evaluate_blur_learning(
                {"placeholder": "GitHub profile URL", "url": "https://apply.yc.com/form"},
                "https://github.com/Jackpkn",
            )
            self.assertIsNotNone(prompt)
            assert prompt is not None
            self.assertEqual(prompt["field_key"], "github_url")
            self.assertEqual(prompt["value"], "https://github.com/Jackpkn")

            # Session-suppressed candidate returns None without writing dismissal DB.
            suppressed: set[tuple[str, str]] = {("github_url", "https://github.com/jackpkn")}
            self.assertIsNone(
                store.evaluate_blur_learning(
                    {"placeholder": "GitHub profile URL"},
                    "https://github.com/Jackpkn",
                    session_suppressed=suppressed,
                )
            )
            self.assertFalse(store.is_dismissed("github_url", "https://github.com/Jackpkn"))

            # Permanent dismissal persists across calls.
            store.dismiss_candidate("github_url", "https://github.com/Jackpkn")
            self.assertTrue(store.is_dismissed("github_url", "https://github.com/Jackpkn"))
            self.assertIsNone(
                store.evaluate_blur_learning(
                    {"placeholder": "GitHub profile URL"},
                    "https://github.com/Jackpkn",
                )
            )

            # Saving an entry stops future learn prompts for that value.
            store.add_or_update("email", "pawan@personal.dev")
            self.assertIsNone(
                store.evaluate_blur_learning({"placeholder": "Work Email"}, "pawan@personal.dev")
            )


class _StubLLMBackend:
    name = "gemini"

    def __init__(self, response_text: str) -> None:
        self.response_text = response_text
        self.calls: list[tuple[str, str]] = []

    def classify(self, event):  # pragma: no cover - unused in smart autofill tests
        raise NotImplementedError

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self.response_text


class SmartAutofillTests(unittest.TestCase):
    def test_smart_autofill_offline_rules_backend_runs_local_first_single_and_multi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("email", "pawan@personal.dev", label="Email")
            store.add_or_update("github_url", "https://github.com/Jackpkn", label="GitHub")
            router = IntentRouter(backend=RuleBasedRouterBackend())

            res = run_smart_autofill(
                store,
                {
                    "request_id": "req-1",
                    "app": "Safari",
                    "url": "https://apply.example.com/form",
                    "placeholder": "Email Address",
                    "is_empty": True,
                    "surrounding_fields": [
                        {"field_index": 1, "placeholder": "GitHub URL", "is_empty": True},
                        {"field_index": 2, "placeholder": "Why do you want to join?", "is_empty": True, "is_multiline": True},
                    ],
                },
                router=router,
            )
            self.assertEqual(res["request_id"], "req-1")
            self.assertEqual(res["mode"], "multi")
            self.assertEqual(len(res["fills"]), 2)
            self.assertEqual(res["fills"][0]["field_index"], 0)
            self.assertEqual(res["fills"][0]["value"], "pawan@personal.dev")
            self.assertEqual(res["fills"][0]["source"], "local")
            self.assertEqual(res["fills"][1]["field_index"], 1)
            self.assertEqual(res["fills"][1]["value"], "https://github.com/Jackpkn")
            self.assertEqual(res["fills"][1]["source"], "local")

            # Unmatched field on offline rules backend returns graceful notice.
            empty_res = run_smart_autofill(
                store,
                {
                    "request_id": "req-2",
                    "app": "Safari",
                    "placeholder": "Tell us your story",
                    "is_empty": True,
                    "is_multiline": True,
                },
                router=router,
            )
            self.assertEqual(empty_res["mode"], "none")
            self.assertEqual(empty_res["fills"], [])
            self.assertTrue(empty_res["notice"])

    def test_smart_autofill_llm_fills_unmatched_and_scrubs_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            store = AutofillStore(db_path=db_path)
            mem = LocalMemoryStore(db_path=db_path)
            store.add_or_update("email", "pawan@personal.dev", label="Email")
            mem.save_memory("Pawan built Tori, a local-first macOS AI assistant.", tags=["project"])

            stub = _StubLLMBackend(
                '```json\n{"fills": ['
                '{"field_index": 1, "label": "Short Pitch", "value": "Built Tori, a local-first macOS AI assistant.", "confidence": 0.91},'
                '{"field_index": 2, "label": "Secret Field", "value": "sk-proj-abcdefghijklmnopqrstuvwxyz123456", "confidence": 0.95},'
                '{"field_index": 3, "label": "Password", "value": "hunter2", "confidence": 0.99}'
                ']}\n```'
            )
            router = IntentRouter(backend=stub)
            res = run_smart_autofill(
                store,
                {
                    "request_id": "req-3",
                    "app": "Google Chrome",
                    "url": "https://apply.yc.com/form?secret=dropme",
                    "placeholder": "Email",
                    "is_empty": True,
                    "surrounding_fields": [
                        {"field_index": 1, "placeholder": "Describe what you are building", "is_empty": True, "is_multiline": True},
                        {"field_index": 2, "placeholder": "Notes", "is_empty": True},
                        {"field_index": 3, "placeholder": "Password", "role": "AXSecureTextField", "is_empty": True},
                    ],
                },
                router=router,
                memory_store=mem,
            )
            self.assertEqual(len(stub.calls), 1)
            # URL query string and password field must never be sent to LLM prompt; memory must be included.
            self.assertNotIn("dropme", stub.calls[0][1])
            self.assertNotIn("Password", stub.calls[0][1])
            self.assertIn("Pawan built Tori", stub.calls[0][1])

            self.assertEqual(res["mode"], "multi")
            self.assertEqual([f["field_index"] for f in res["fills"]], [0, 1])
            self.assertEqual(res["fills"][0]["source"], "local")
            self.assertEqual(res["fills"][1]["source"], "ai")
            self.assertEqual(res["fills"][1]["value"], "Built Tori, a local-first macOS AI assistant.")

    def test_smart_autofill_respects_cancel_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            stub = _StubLLMBackend('{"fills": [{"field_index": 0, "label": "Pitch", "value": "Hi", "confidence": 0.9}]}')
            router = IntentRouter(backend=stub)
            cancel = threading.Event()
            cancel.set()
            res = run_smart_autofill(
                store,
                {"request_id": "req-4", "app": "Safari", "placeholder": "Tell us more", "is_empty": True},
                router=router,
                cancel_event=cancel,
            )
            self.assertEqual(stub.calls, [])
            self.assertEqual(res["fills"], [])


if __name__ == "__main__":
    unittest.main()
