from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from clipagent.context import capture_active_screen_image, should_auto_capture_screen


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


if __name__ == "__main__":
    unittest.main()
