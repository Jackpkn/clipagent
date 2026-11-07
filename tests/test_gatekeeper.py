import unittest

from clipagent.models import ClipboardSnapshot
from clipagent.gatekeeper import Gatekeeper


class GatekeeperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = Gatekeeper()

    def test_drops_concealed_pasteboard_entries_from_password_managers(self) -> None:
        snap = ClipboardSnapshot(
            change_count=10,
            text="Please send the Q4 report to Sarah by Friday afternoon",
            types=("public.utf8-plain-text", "org.nspasteboard.ConcealedType"),
            frontmost_app="Google Chrome",
            bundle_id="com.google.Chrome",
            timestamp=1000.0,
        )
        verdict = self.gate.evaluate(snap)
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.reason, "concealed_type")

    def test_drops_transient_pasteboard_entries(self) -> None:
        snap = ClipboardSnapshot(
            change_count=11,
            text="Action item: review contract tomorrow morning",
            types=("public.utf8-plain-text", "org.nspasteboard.TransientType"),
            frontmost_app="Slack",
            bundle_id="com.tinyspeck.slackmacgap",
            timestamp=1001.0,
        )
        verdict = self.gate.evaluate(snap)
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.reason, "concealed_type")

    def test_drops_copies_from_blocked_apps_including_mail_loop_prevention(self) -> None:
        for app in ("1Password", "Keychain Access", "Bitwarden", "Mail"):
            snap = ClipboardSnapshot(
                change_count=12,
                text="Hi Priya, following up on our pricing call from Tuesday.",
                types=("public.utf8-plain-text",),
                frontmost_app=app,
                bundle_id="com.example.app",
                timestamp=1002.0,
            )
            verdict = self.gate.evaluate(snap)
            self.assertFalse(verdict.allowed, msg=f"Expected {app} to be blocked")
            self.assertEqual(verdict.reason, "blocked_app")

    def test_drops_api_keys_private_keys_jwts_and_otps(self) -> None:
        secret_samples = [
            ("sk-proj-abcdef1234567890abcdef1234567890", "secret_detected"),
            ("AIzaSyD-9876543210abcdefghijklmnopqrstuvw", "secret_detected"),
            ("ghp_1234567890abcdefghijklmnopqrstuvwxyzABCD", "secret_detected"),
            ("AKIAIOSFODNN7EXAMPLE", "secret_detected"),
            ("-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQE\n-----END PRIVATE KEY-----", "secret_detected"),
            ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "secret_detected"),
            ("482910", "otp_code"),
        ]
        for idx, (sample, expected_reason) in enumerate(secret_samples, start=20):
            snap = ClipboardSnapshot(
                change_count=idx,
                text=sample,
                types=("public.utf8-plain-text",),
                frontmost_app="Slack",
                bundle_id="com.tinyspeck.slackmacgap",
                timestamp=1000.0 + idx,
            )
            verdict = self.gate.evaluate(snap)
            self.assertFalse(verdict.allowed, msg=f"Sample leaked: {sample[:20]}")
            self.assertEqual(verdict.reason, expected_reason)

    def test_drops_short_snippets_and_bare_urls_but_allows_urls_with_instructions(self) -> None:
        short_snap = ClipboardSnapshot(
            change_count=30,
            text="sounds good",
            types=("public.utf8-plain-text",),
            frontmost_app="Slack",
            bundle_id="com.tinyspeck.slackmacgap",
            timestamp=1030.0,
        )
        self.assertEqual(self.gate.evaluate(short_snap).reason, "too_short")

        bare_url = ClipboardSnapshot(
            change_count=31,
            text="https://docs.google.com/spreadsheets/d/1234567890/edit",
            types=("public.utf8-plain-text",),
            frontmost_app="Google Chrome",
            bundle_id="com.google.Chrome",
            timestamp=1031.0,
        )
        self.assertEqual(self.gate.evaluate(bare_url).reason, "bare_url")

        url_with_context = ClipboardSnapshot(
            change_count=32,
            text="Send Rahul this deck before 5pm: https://docs.google.com/presentation/d/abc",
            types=("public.utf8-plain-text",),
            frontmost_app="Slack",
            bundle_id="com.tinyspeck.slackmacgap",
            timestamp=1032.0,
        )
        verdict = self.gate.evaluate(url_with_context)
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.reason, "passed")

    def test_suppresses_agent_self_writes_and_consecutive_duplicates(self) -> None:
        self.gate.mark_self_write("Drafted reply text written by ClipAgent itself")
        self_snap = ClipboardSnapshot(
            change_count=40,
            text="Drafted reply text written by ClipAgent itself",
            types=("public.utf8-plain-text",),
            frontmost_app="Slack",
            bundle_id="com.tinyspeck.slackmacgap",
            timestamp=1040.0,
        )
        self.assertEqual(self.gate.evaluate(self_snap).reason, "self_write")

        msg = "Hey Pawan, can you email the signed NDA to legal@acme.io by tomorrow?"
        first = ClipboardSnapshot(
            change_count=41,
            text=msg,
            types=("public.utf8-plain-text",),
            frontmost_app="WhatsApp",
            bundle_id="net.whatsapp.WhatsApp",
            timestamp=1041.0,
        )
        second = ClipboardSnapshot(
            change_count=42,
            text=msg,
            types=("public.utf8-plain-text",),
            frontmost_app="WhatsApp",
            bundle_id="net.whatsapp.WhatsApp",
            timestamp=1045.0,
        )
        self.assertTrue(self.gate.evaluate(first).allowed)
        dup_verdict = self.gate.evaluate(second)
        self.assertFalse(dup_verdict.allowed)
        self.assertEqual(dup_verdict.reason, "duplicate")


if __name__ == "__main__":
    unittest.main()

