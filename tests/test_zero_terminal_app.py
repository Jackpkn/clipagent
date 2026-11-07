from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest

from clipagent.appbundle import build_macos_app_bundle
from clipagent.clipboard import ClipboardTracker
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot


class _SeqProbe:
    def __init__(self, items: list[ClipboardSnapshot]) -> None:
        self._items = items
        self._i = 0

    def read(self) -> ClipboardSnapshot:
        val = self._items[self._i]
        if self._i < len(self._items) - 1:
            self._i += 1
        return val


class ZeroTerminalAppTests(unittest.TestCase):
    def test_default_double_copy_window_accepts_natural_human_cadence(self) -> None:
        text = "Please email Rahul that the Q4 forecast is ready"
        probe = _SeqProbe(
            [
                ClipboardSnapshot(change_count=10, text="boot", timestamp=1.0),
                ClipboardSnapshot(change_count=11, text=text, frontmost_app="Chrome", timestamp=2.0),
                # 0.85s later (previously dropped by 0.55s window!) -> should trigger double_copy
                ClipboardSnapshot(change_count=12, text=text, frontmost_app="Chrome", timestamp=2.85),
            ]
        )
        tracker = ClipboardTracker(probe=probe, double_copy=True)
        self.assertIsNone(tracker.poll())
        self.assertIsNone(tracker.poll())
        fired = tracker.poll()
        self.assertIsNotNone(fired)
        assert fired is not None
        self.assertEqual(fired[1], "double_copy")

    def test_gatekeeper_allows_intentional_repeat_double_copy_while_blocking_self_write_and_secrets(self) -> None:
        gk = Gatekeeper()
        snap = ClipboardSnapshot(
            change_count=20,
            text="Schedule a design review tomorrow at 4pm",
            frontmost_app="Notes",
        )
        first = gk.evaluate(snap)
        self.assertTrue(first.allowed)

        # Single-copy mode still suppresses consecutive duplicate
        dup_single = gk.evaluate(snap, allow_duplicate=False)
        self.assertFalse(dup_single.allowed)
        self.assertEqual(dup_single.reason, "duplicate")

        # Explicit double-copy mode allows re-running the same selected text
        dup_double = gk.evaluate(snap, allow_duplicate=True)
        self.assertTrue(dup_double.allowed)

        # Self-writes and secrets remain strictly blocked even with allow_duplicate=True
        gk.mark_self_write("Drafted chat reply from ClipAgent")
        self_snap = ClipboardSnapshot(
            change_count=21,
            text="Drafted chat reply from ClipAgent",
            frontmost_app="Slack",
        )
        self.assertEqual(gk.evaluate(self_snap, allow_duplicate=True).reason, "self_write")

        secret_snap = ClipboardSnapshot(
            change_count=22,
            text="sk-proj-1234567890abcdefghijklmno",
            frontmost_app="Terminal",
        )
        self.assertEqual(gk.evaluate(secret_snap, allow_duplicate=True).reason, "secret_detected")

    def test_build_macos_app_bundle_creates_runnable_clipagent_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_app = Path(tmp) / "ClipAgent.app"
            build_macos_app_bundle(out_app)
            # Rebuild over existing bundle to verify arm64 inode replacement (no SIGKILL -9)
            built = build_macos_app_bundle(out_app)
            self.assertEqual(built, out_app.resolve())

            info_plist = out_app / "Contents" / "Info.plist"
            exec_bin = out_app / "Contents" / "MacOS" / "ClipAgent"
            self.assertTrue(info_plist.is_file())
            self.assertTrue(exec_bin.is_file())

            plist_data = plistlib.loads(info_plist.read_bytes())
            self.assertTrue(plist_data["LSUIElement"])
            self.assertEqual(plist_data["CFBundleIdentifier"], "com.clipagent.desktop")
            self.assertTrue(str(plist_data["ClipAgentBinPath"]).endswith("bin/clipagent"))

            state_dir = Path(tmp) / "state"
            proc = subprocess.run(
                [str(exec_bin), "--self-test", "--state-dir", str(state_dir)],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("MENUBAR_SELF_TEST_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
