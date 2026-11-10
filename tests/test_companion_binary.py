import os
from pathlib import Path
import subprocess
import unittest


class CompanionBinaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parents[1]
        self.swift_src = self.repo_root / "native" / "companion.swift"
        self.bin_path = self.repo_root / "bin" / "clipagent-companion"
        self.gif_path = self.repo_root / "assets" / "companion.gif"
        self.apng_path = self.repo_root / "assets" / "companion.apng"
        self.typing_apng_path = self.repo_root / "assets" / "companion_typing.apng"
        self.thinking_apng_path = self.repo_root / "assets" / "companion_thinking.apng"
        self.done_apng_path = self.repo_root / "assets" / "companion_done.apng"

    def test_assets_and_swift_source_exist(self) -> None:
        self.assertTrue(self.swift_src.exists(), "native/companion.swift should exist")
        for path in (
            self.gif_path,
            self.apng_path,
            self.typing_apng_path,
            self.thinking_apng_path,
            self.done_apng_path,
        ):
            self.assertTrue(path.exists(), f"{path.name} should exist")
            self.assertGreater(path.stat().st_size, 10_000, f"{path.name} should be non-trivial")

        src_text = self.swift_src.read_text(encoding="utf-8")
        self.assertIn("FirstMouseHostingView", src_text)
        self.assertIn("PromptNSTextField", src_text)
        self.assertIn("typingGazeProgress", src_text)
        self.assertIn("keystrokeBounce", src_text)
        self.assertIn("ActiveCapsuleBorder", src_text)
        self.assertIn("readSelectedTextFromApp", src_text)
        self.assertIn("ExpandedDoneCardView", src_text)
        self.assertIn("HistoryDrawerView", src_text)
        self.assertIn("enableCompanionDragAndDrop", src_text)
        self.assertIn("companion_typing", src_text)
        self.assertIn("companion_thinking", src_text)
        self.assertIn("companion_done", src_text)
        self.assertIn("QuickActionChip", src_text)
        self.assertIn("submitRefinement", src_text)
        self.assertIn("VoiceDictationController", src_text)
        self.assertIn("historySearchQuery", src_text)
        self.assertIn("togglePinHistoryItem", src_text)

        probe_src = (self.repo_root / "native" / "clipprobe.swift").read_text(encoding="utf-8")
        self.assertIn("VNRecognizeTextRequest", probe_src)
        self.assertIn("ocr_text", probe_src)

    def test_companion_binary_executable_and_self_test(self) -> None:
        self.assertTrue(self.bin_path.exists(), "bin/clipagent-companion should be compiled")
        self.assertTrue(os.access(self.bin_path, os.X_OK), "bin/clipagent-companion should be executable")

        proc = subprocess.run(
            [str(self.bin_path), "--self-test"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        self.assertIn("COMPANION_SELF_TEST_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
