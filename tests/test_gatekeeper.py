import unittest

from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot


class GatekeeperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = Gatekeeper()

    def test_drops_concealed_and_transient_pasteboard_entries(self) -> None:
        for ptype in ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType"):
            snap = ClipboardSnapshot(
                change_count=10,
                text="my-vault-entry",
                types=("public.utf8-plain-text", ptype),
                frontmost_app="Google Chrome",
                bundle_id="com.google.Chrome",
                timestamp=1000.0,
            )
            verdict = self.gate.evaluate(snap)
            self.assertFalse(verdict.allowed)
            self.assertEqual(verdict.reason, "concealed_type")

    def test_drops_password_manager_apps_and_custom_muted_apps(self) -> None:
        for app in ("1Password", "Keychain Access", "Bitwarden", "Passwords"):
            snap = ClipboardSnapshot(
                change_count=12,
                text="vault item",
                types=("public.utf8-plain-text",),
                frontmost_app=app,
                timestamp=1002.0,
            )
            verdict = self.gate.evaluate(snap)
            self.assertFalse(verdict.allowed, msg=f"Expected {app} to be blocked")
            self.assertEqual(verdict.reason, "blocked_app")

        self.gate.set_custom_ignored_apps(["Discord"])
        muted_snap = ClipboardSnapshot(
            change_count=13,
            text="Hello from Discord",
            types=("public.utf8-plain-text",),
            frontmost_app="discord",
            timestamp=1003.0,
        )
        self.assertEqual(self.gate.evaluate(muted_snap).reason, "blocked_app")

    def test_allows_short_words_bare_urls_numbers_and_mail_copies(self) -> None:
        samples = [
            ("Kubernetes", "Google Chrome"),
            ("https://docs.google.com/spreadsheets/d/1234567890/edit", "Safari"),
            ("482910", "Messages"),
            ("Hi Priya, let's sync tomorrow at 3pm.", "Mail"),
        ]
        for idx, (text, app) in enumerate(samples, start=20):
            snap = ClipboardSnapshot(
                change_count=idx,
                text=text,
                types=("public.utf8-plain-text",),
                frontmost_app=app,
                timestamp=1000.0 + idx,
            )
            verdict = self.gate.evaluate(snap)
            self.assertTrue(verdict.allowed, msg=f"Expected ({text!r}, {app}) to pass")
            self.assertEqual(verdict.reason, "passed")

    def test_suppresses_agent_self_writes_and_consecutive_duplicates(self) -> None:
        self.gate.mark_self_write("Drafted reply text written by ClipAgent itself")
        self_snap = ClipboardSnapshot(
            change_count=40,
            text="Drafted reply text written by ClipAgent itself",
            types=("public.utf8-plain-text",),
            frontmost_app="Slack",
            timestamp=1040.0,
        )
        self.assertEqual(self.gate.evaluate(self_snap).reason, "self_write")

        msg = "Remind me to renew the domain tomorrow"
        first = ClipboardSnapshot(change_count=41, text=msg, frontmost_app="WhatsApp", timestamp=1041.0)
        second = ClipboardSnapshot(change_count=42, text=msg, frontmost_app="WhatsApp", timestamp=1045.0)
        self.assertTrue(self.gate.evaluate(first).allowed)
        dup_verdict = self.gate.evaluate(second)
        self.assertFalse(dup_verdict.allowed)
        self.assertEqual(dup_verdict.reason, "duplicate")
        self.assertTrue(self.gate.evaluate(second, allow_duplicate=True).allowed)


if __name__ == "__main__":
    unittest.main()
