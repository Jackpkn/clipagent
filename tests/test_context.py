from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from clipagent.context import (
    capture_active_screen_image,
    extract_copied_files_context,
    extract_single_http_url,
    fetch_url_readable_context,
    html_to_readable_text,
    is_safe_public_url,
    is_sensitive_file_path,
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

    def test_finder_copied_files_pdf_text_and_secret_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            py_file = root / "worker.py"
            py_file.write_text("def handler(x: int) -> int:\n    return x * 2\n", encoding="utf-8")

            env_file = root / ".env.production"
            env_file.write_text("GEMINI_API_KEY=super-secret-value\n", encoding="utf-8")

            pdf_file = root / "Q4_Report.pdf"
            pdf_file.write_bytes(b"%PDF-1.4\n")

            img_file = root / "diagram.png"
            img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)

            self.assertTrue(is_sensitive_file_path(env_file))
            self.assertTrue(is_sensitive_file_path(root / "server.pem"))
            self.assertFalse(is_sensitive_file_path(py_file))

            res = extract_copied_files_context(
                [str(py_file), str(env_file), str(pdf_file)],
                pdf_reader=lambda p: f"Revenue grew 42% YoY in {p.name}." if p == pdf_file else "",
            )
            content = res["content"]
            self.assertIn("def handler(x: int) -> int:", content)
            self.assertIn("Withheld — sensitive credential/key file", content)
            self.assertNotIn("super-secret-value", content)
            self.assertIn("Revenue grew 42% YoY in Q4_Report.pdf.", content)
            self.assertEqual(res["labels"], ["worker.py", ".env.production", "Q4_Report.pdf"])

            img_res = extract_copied_files_context([str(img_file)])
            self.assertEqual(img_res["image_path"], str(img_file))
            self.assertEqual(img_res["image_mime_type"], "image/png")

    def test_capture_active_screen_image_downscales_oversized_png_via_sips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            seen_cmds: list[list[str]] = []

            def _runner_ok(cmd: list[str]) -> int:
                seen_cmds.append(cmd)
                if cmd[0].endswith("screencapture"):
                    Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 600_000)
                    return 0
                if cmd[0].endswith("sips"):
                    out_idx = cmd.index("--out") + 1
                    Path(cmd[out_idx]).write_bytes(b"\xff\xd8\xff\xe0" + b"B" * 24_000)
                    return 0
                return 1

            path = capture_active_screen_image(state_dir, runner=_runner_ok)
            self.assertTrue(path.endswith("screen_look.jpg"))
            self.assertTrue(Path(path).is_file())
            self.assertEqual(len(seen_cmds), 2)
            self.assertIn("/usr/bin/sips", seen_cmds[1][0])
            self.assertIn("jpeg", seen_cmds[1])

            # Fallback cleanly to PNG if sips fails
            def _runner_sips_fail(cmd: list[str]) -> int:
                if cmd[0].endswith("screencapture"):
                    Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 600_000)
                    return 0
                return 1

            state_dir2 = Path(tmp) / "fallback"
            fallback_path = capture_active_screen_image(state_dir2, runner=_runner_sips_fail)
            self.assertTrue(fallback_path.endswith("screen_look.png"))


if __name__ == "__main__":
    unittest.main()
