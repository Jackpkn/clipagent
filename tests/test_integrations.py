from datetime import datetime, timezone
import unittest
import urllib.parse

from clipagent.integrations import (
    build_apple_calendar_script,
    build_gmail_compose_url,
    build_google_calendar_url,
    parse_event_window,
)


class IntegrationsTests(unittest.TestCase):
    def test_build_gmail_compose_url_encodes_recipient_subject_and_multiline_body(self) -> None:
        url = build_gmail_compose_url(
            recipient="legal@acme.io",
            subject="Re: Signed NDA & Terms",
            body="Hi team,\n\nAttached is the NDA.\nBest, Pawan",
        )
        parsed = urllib.parse.urlparse(url)
        self.assertEqual(parsed.netloc, "mail.google.com")
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(params["view"], ["cm"])
        self.assertEqual(params["fs"], ["1"])
        self.assertEqual(params["to"], ["legal@acme.io"])
        self.assertEqual(params["su"], ["Re: Signed NDA & Terms"])
        self.assertIn("Attached is the NDA.", params["body"][0])

    def test_parse_event_window_handles_tomorrow_clock_time_and_iso_dates(self) -> None:
        anchor = datetime(2026, 11, 7, 14, 0, tzinfo=timezone.utc)  # Saturday
        start, end = parse_event_window("tomorrow at 3:30pm", now=anchor, duration_minutes=45)
        self.assertEqual((start.year, start.month, start.day, start.hour, start.minute), (2026, 11, 8, 15, 30))
        self.assertEqual(int((end - start).total_seconds()), 45 * 60)

        iso_start, iso_end = parse_event_window("2026-11-12 11:00", now=anchor)
        self.assertEqual((iso_start.year, iso_start.month, iso_start.day, iso_start.hour), (2026, 11, 12, 11))
        self.assertEqual(int((iso_end - iso_start).total_seconds()), 30 * 60)

    def test_build_google_calendar_url_formats_utc_template_link(self) -> None:
        anchor = datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)
        url = build_google_calendar_url(
            title="Design Sync with Priya",
            details="Review clipagent menu bar UX",
            due_date="2026-11-08 16:00",
            now=anchor,
        )
        parsed = urllib.parse.urlparse(url)
        self.assertEqual(parsed.netloc, "calendar.google.com")
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(params["action"], ["TEMPLATE"])
        self.assertEqual(params["text"], ["Design Sync with Priya"])
        self.assertEqual(params["dates"], ["20261108T160000Z/20261108T163000Z"])

    def test_build_apple_calendar_script_uses_locale_safe_relative_offsets_and_escapes_quotes(self) -> None:
        anchor = datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)
        start = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)
        end = datetime(2026, 11, 7, 12, 30, tzinfo=timezone.utc)
        script = build_apple_calendar_script(
            title='Sync "Q4" Plan',
            details="Line 1",
            start=start,
            end=end,
            now=anchor,
        )
        self.assertIn('tell application "Calendar"', script)
        self.assertIn("+ 7200", script)
        self.assertIn("+ 1800", script)
        self.assertIn('Sync \\"Q4\\" Plan', script)


if __name__ == "__main__":
    unittest.main()
