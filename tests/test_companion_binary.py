import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class CompanionBinaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parents[1]
        self.swift_src = self.repo_root / "native" / "companion.swift"
        self.bin_path = self.repo_root / "bin" / "tori-companion"
        self.gif_path = self.repo_root / "assets" / "companion.gif"
        self.apng_path = self.repo_root / "assets" / "companion.apng"
        self.typing_apng_path = self.repo_root / "assets" / "companion_typing.apng"
        self.thinking_apng_path = self.repo_root / "assets" / "companion_thinking.apng"
        self.done_apng_path = self.repo_root / "assets" / "companion_done.apng"

    def test_assets_and_swift_source_exist_and_have_no_legacy_bloat(self) -> None:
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
        for expected in (
            "FirstMouseHostingView",
            "FirstMouseTextField",
            "PromptNSTextField",
            "OutputReaderPanel",
            "OutputReaderView",
            "MarkdownDocumentView",
            "parseMarkdownBlocks",
            "styledInlineMarkdown",
            "ReaderLayoutMetrics",
            "estimateIdealReaderSize",
            "fitReaderPanel",
            "minimizeReader",
            "reopenReader",
            "VoiceDictationController",
            "CopyNudgeItem",
            "NudgeMicroAction",
            "--ask-first",
            "override func hitTest",
            "viewDidMoveToWindow",
            "ignoringOtherApps: true",
            "muteApp",
            "unmuteAllApps",
            "typingGazeX",
            "drawOwlEyes",
            "promptPlaceholder",
            "PendingCommandPrompt",
            "stream_chunk",
            "confirm_command",
            "Launch at Login",
            "Snip Screen Region",
            "clear_session",
            "ToriUseBundledRuntime",
            "AIConfigView",
            "NSStatusBar",
            "AI Model & API Key",
            "update_ai_config",
            "populateStatusMenu",
            "MarkdownTableView",
            "cancelActiveRequest",
            "cancel_request",
            "collectPermissionHealth",
            "parseGitHubLatestRelease",
            "Check for Updates…",
            "macOS Permissions",
            "Pause Tori",
            "Quit Tori",
            "PendingWatchAlert",
            "WatchAlertCapsuleView",
            "watch_alert_response",
            "watch_alert",
            "Confirm Goal",
            "Draft Plan",
            "Not Relevant",
            "Snooze 30d",
        ):
            self.assertIn(expected, src_text)

        for removed_bloat in (
            "ExpandedDoneCardView",
            "HistoryDrawerView",
            "QuickActionChip",
            "ApprovalRequestItem",
            "readSelectedTextFromApp",
            "enableCompanionDragAndDrop",
            "clipboardPollTimer",
            "triggerSmartExplain",
            "triggerSmartRemindMe",
            "triggerExplainScreen",
            "keystrokeBounce",
            "Ask ClipAgent",
            "Pause ClipAgent",
            "Quit ClipAgent",
            "⌥Space",
            "Color.black.opacity(0.26)",
        ):
            self.assertNotIn(removed_bloat, src_text)

        probe_src = (self.repo_root / "native" / "clipprobe.swift").read_text(encoding="utf-8")
        self.assertIn("VNRecognizeTextRequest", probe_src)
        self.assertIn("ocr_text", probe_src)
        self.assertIn("file_paths", probe_src)
        self.assertIn("PDFDocument", probe_src)
        self.assertTrue((self.repo_root / "native" / "autofill_engine.swift").is_file())
        self.assertTrue((self.repo_root / "native" / "autofill_panel.swift").is_file())

    def test_companion_binary_executable_and_self_test(self) -> None:
        self.assertTrue(self.bin_path.exists(), "bin/tori-companion should be compiled")
        self.assertTrue(os.access(self.bin_path, os.X_OK), "bin/tori-companion should be executable")

        with tempfile.TemporaryDirectory() as tmpdir:
            proc = subprocess.run(
                [str(self.bin_path), "--self-test", "--state-dir", tmpdir],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=10,
            )
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        self.assertIn("COMPANION_SELF_TEST_OK", proc.stdout)
        self.assertIn("UI_CLICK_HITTEST_OK", proc.stdout)
        self.assertIn("READER_MARKDOWN_OK", proc.stdout)
        self.assertIn("WATCH_ALERT_CARD_OK", proc.stdout)
        self.assertIn("WATCHDOG_RECOVERY_OK", proc.stdout)
        self.assertIn("AUTOFILL_ENGINE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
