from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import unittest
import urllib.parse

from clipagent.integrations import (
    build_apple_calendar_script,
    build_gmail_compose_url,
    build_google_calendar_url,
    escape_applescript,
    extract_first_email,
    list_recent_local_files,
    parse_event_window,
    resolve_local_attachment,
)


class IntegrationsTests(unittest.TestCase):
    def test_parse_event_window_handles_tomorrow_clock_time_and_iso_dates(self) -> None:
        anchor = datetime(2026, 11, 7, 14, 0, tzinfo=timezone.utc)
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
            details="Review clipagent UX",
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
        self.assertEqual(escape_applescript('a"b\\c'), 'a\\"b\\\\c')

    def test_build_gmail_compose_url_and_general_local_file_resolver(self) -> None:
        self.assertEqual(
            extract_first_email("Send deck to chris.d@iserveworld.com right now"),
            "chris.d@iserveworld.com",
        )
        gmail_url = build_gmail_compose_url(
            to="chris.d@iserveworld.com",
            subject="Forward Deployed AI Engineer (#C3) — Pawan Kumar",
            body="Hey Chris,\n\nI've attached my profile.",
        )
        parsed = urllib.parse.urlparse(gmail_url)
        self.assertEqual(parsed.netloc, "mail.google.com")
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(params["view"], ["cm"])
        self.assertEqual(params["fs"], ["1"])
        self.assertEqual(params["to"], ["chris.d@iserveworld.com"])
        self.assertIn("Forward Deployed AI Engineer", params["su"][0])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            downloads = root / "Downloads"
            docs = root / "Documents"
            downloads.mkdir()
            docs.mkdir()

            # Arbitrary filenames of any type (no hardcoded "cv" required!)
            diagram = docs / "Q4_Architecture_Diagram.png"
            diagram.write_bytes(b"\x89PNG\r\n\x1a\n")
            os.utime(diagram, (1_700_000_000, 1_700_000_000))

            profile_pdf = downloads / "PK_SWE_2026_Final.pdf"
            profile_pdf.write_bytes(b"%PDF-1.4")
            os.utime(profile_pdf, (1_750_000_000, 1_750_000_000))

            recent = list_recent_local_files([downloads, docs], limit=10)
            self.assertEqual(recent, [profile_pdf.resolve(), diagram.resolve()])

            # 1. Exact path selected semantically by Gemini from Available Local Files
            resolved_exact = resolve_local_attachment(
                attachment_path=str(profile_pdf),
                search_dirs=[downloads, docs],
                runner=lambda _: (1, ""),
            )
            self.assertEqual(resolved_exact, profile_pdf.resolve())

            # 2. General Spotlight / keyword fallback for any file format
            resolved_query = resolve_local_attachment(
                attachment_query="Architecture Diagram",
                search_dirs=[downloads, docs],
                runner=lambda _: (1, ""),
            )
            self.assertEqual(resolved_query, diagram.resolve())

            # 3. Cache/plugin/test files on Desktop must NEVER pollute or outrank real user documents
            desktop = root / "Desktop"
            bogus_dir = desktop / "codex_export" / "plugins" / "cache" / "codex-slides" / "src"
            bogus_dir.mkdir(parents=True)
            bogus_js = bogus_dir / "workflowResume.test.mjs"
            bogus_js.write_text("export const test = true;\n", encoding="utf-8")
            os.utime(bogus_js, (1_900_000_000, 1_900_000_000))

            real_resume = downloads / "Pawan_Kumar_Resume.pdf"
            real_resume.write_bytes(b"%PDF-1.4")
            os.utime(real_resume, (1_800_000_000, 1_800_000_000))

            recent_filtered = list_recent_local_files([downloads, docs, desktop], limit=20)
            self.assertIn(real_resume.resolve(), recent_filtered)
            self.assertNotIn(bogus_js.resolve(), recent_filtered)

            resolved_resume = resolve_local_attachment(
                attachment_query="pawan cv resume",
                search_dirs=[downloads, docs, desktop],
                runner=lambda _: (0, f"{bogus_js}\n"),
            )
            self.assertEqual(resolved_resume, real_resume.resolve())


if __name__ == "__main__":
    unittest.main()
