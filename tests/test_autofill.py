from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from clipagent.settings import load_user_settings, save_user_settings
from clipagent.autofill import (
    AutofillStore,
    extract_url_host,
    is_sensitive_field,
    is_sensitive_value,
    resolve_canonical_field_key,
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


if __name__ == "__main__":
    unittest.main()
