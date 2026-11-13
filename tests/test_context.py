from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from clipagent.context import (
    capture_active_screen_image,
    extract_single_http_url,
    fetch_url_readable_context,
    html_to_readable_text,
    is_safe_public_url,
    should_auto_capture_screen,
)


class ScreenContextTests(unittest.TestCase):
    def test_should_auto_capture_screen_detects_screen_and_deictic_prompts(self) -> None:
        self.assertTrue(should_auto_capture_screen("What is on my screen right now?", has_explicit_context=False))
        self.assertTrue(should_auto_capture_screen("Explain this window", has_explicit_context=True))
        self.assertTrue(should_auto_capture_screen("Summarize this", has_explicit_context=False))
        self.assertFalse(should_auto_capture_screen("Summarize this", has_explicit_context=True))
        self.assertFalse(should_auto_capture_screen("What is the capital of Japan?", has_explicit_context=False))

    def test_capture_active_screen_image_returns_path_when_png_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)

            def _fake_run(cmd, **_kwargs):
                out_file = Path(cmd[-1])
                out_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 128)

                class _Proc:
                    returncode = 0

                return _Proc()

            with patch("clipagent.context.subprocess.run", side_effect=_fake_run):
                path = capture_active_screen_image(state_dir)
                self.assertTrue(path.endswith("screen_look.png"))
                self.assertTrue(Path(path).is_file())

    def test_safe_url_validation_and_readable_html_extraction(self) -> None:
        self.assertEqual(
            extract_single_http_url("  https://docs.python.org/3/library/asyncio.html  "),
            "https://docs.python.org/3/library/asyncio.html",
        )
        self.assertEqual(extract_single_http_url("check https://example.com right now"), "")
        self.assertEqual(extract_single_http_url("file:///etc/passwd"), "")

        self.assertTrue(is_safe_public_url("https://github.com/Jackpkn/clipagent"))
        self.assertFalse(is_safe_public_url("http://localhost:8080/admin"))
        self.assertFalse(is_safe_public_url("http://127.0.0.1:11434/api/tags"))
        self.assertFalse(is_safe_public_url("http://192.168.1.10/router"))
        self.assertFalse(is_safe_public_url("http://169.254.169.254/latest/meta-data/"))
        self.assertFalse(is_safe_public_url("http://internal.local/secret"))

        sample_html = """
        <html>
          <head>
            <title>  Tori Architecture Guide  </title>
            <script>window.secret = 'ignore_me';</script>
            <style>body { color: white; }</style>
          </head>
          <body>
            <h1>Overview</h1>
            <p>Tori streams Gemini tokens in real time.</p>
            <ul><li>Zero-terminal setup</li><li>60fps eye tracking</li></ul>
          </body>
        </html>
        """
        title, text = html_to_readable_text(sample_html)
        self.assertEqual(title, "Tori Architecture Guide")
        self.assertIn("Overview", text)
        self.assertIn("- Zero-terminal setup", text)
        self.assertNotIn("ignore_me", text)

        fetched = fetch_url_readable_context(
            "https://example.com/guide",
            opener=lambda _url, _timeout: ("text/html; charset=utf-8", sample_html.encode("utf-8")),
        )
        self.assertIsNotNone(fetched)
        assert fetched is not None
        self.assertEqual(fetched["title"], "Tori Architecture Guide")
        self.assertIn("Tori streams Gemini tokens", fetched["content"])

        # Blocked private/local URLs must never even invoke opener
        self.assertIsNone(
            fetch_url_readable_context(
                "http://127.0.0.1:8000/private",
                opener=lambda _u, _t: ("text/plain", b"should-not-run"),
            )
        )


if __name__ == "__main__":
    unittest.main()
