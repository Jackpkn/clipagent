from pathlib import Path
import tempfile
import unittest

from clipagent.contacts import ContactResolver, extract_recipient_hint


class ContactResolverTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.os_calls: list[list[str]] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_contacts_runner(self, cmd: list[str]) -> tuple[int, str]:
        self.os_calls.append(cmd)
        joined = " ".join(cmd)
        if "Priya" in joined:
            return (0, "priya.sharma@acme.io, priya.personal@gmail.com")
        return (0, "")

    def test_passes_through_valid_email_and_angle_bracket_address_without_os_call(self) -> None:
        resolver = ContactResolver(
            state_dir=self.state_dir,
            command_runner=self._fake_contacts_runner,
        )
        self.assertEqual(resolver.resolve("legal@acme.io"), "legal@acme.io")
        self.assertEqual(resolver.resolve("Rahul Verma <rahul@acme.io>"), "rahul@acme.io")
        self.assertEqual(len(self.os_calls), 0)

    def test_resolves_from_local_aliases_case_insensitively_and_first_name(self) -> None:
        resolver = ContactResolver(
            state_dir=self.state_dir,
            command_runner=self._fake_contacts_runner,
            macos_contacts=False,
        )
        resolver.add_alias("Rahul Verma", "rahul@acme.io")
        self.assertEqual(resolver.resolve("rahul verma"), "rahul@acme.io")
        self.assertEqual(resolver.resolve("Rahul"), "rahul@acme.io")
        self.assertEqual(resolver.list_aliases(), {"Rahul Verma": "rahul@acme.io"})

    def test_falls_back_to_macos_contacts_app_and_escapes_queries(self) -> None:
        resolver = ContactResolver(
            state_dir=self.state_dir,
            command_runner=self._fake_contacts_runner,
            macos_contacts=True,
        )
        email = resolver.resolve('Priya "Ops"')
        self.assertEqual(email, "priya.sharma@acme.io")
        self.assertEqual(len(self.os_calls), 1)
        self.assertIn('Priya \\"Ops\\"', " ".join(self.os_calls[0]))

    def test_extracts_recipient_name_hint_from_natural_copy(self) -> None:
        self.assertEqual(extract_recipient_hint("Please email Rahul the Q4 deck"), "Rahul")
        self.assertEqual(extract_recipient_hint("Reply to Priya Sharma about deploy"), "Priya Sharma")
        self.assertEqual(extract_recipient_hint("Remind me to buy milk"), "")


if __name__ == "__main__":
    unittest.main()
