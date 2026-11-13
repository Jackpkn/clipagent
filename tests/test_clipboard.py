import json
import unittest

from clipagent.models import ClipboardSnapshot
from clipagent.clipboard import ClipboardTracker, parse_probe_payload


class FakeProbe:
    def __init__(self, snapshots: list[ClipboardSnapshot]) -> None:
        self._snapshots = list(snapshots)
        self._idx = 0

    def read(self) -> ClipboardSnapshot:
        snap = self._snapshots[self._idx]
        if self._idx < len(self._snapshots) - 1:
            self._idx += 1
        return snap


class ClipboardTrackerTests(unittest.TestCase):
    def test_single_copy_ignores_boot_baseline_and_emits_only_on_change_count_increment(self) -> None:
        probe = FakeProbe(
            [
                ClipboardSnapshot(change_count=5, text="Old leftover text from earlier", timestamp=10.0),
                ClipboardSnapshot(change_count=5, text="Old leftover text from earlier", timestamp=10.3),
                ClipboardSnapshot(
                    change_count=6,
                    text="Can you send the updated invoice to finance@acme.com today?",
                    frontmost_app="Slack",
                    timestamp=10.6,
                ),
                ClipboardSnapshot(
                    change_count=6,
                    text="Can you send the updated invoice to finance@acme.com today?",
                    frontmost_app="Slack",
                    timestamp=10.9,
                ),
            ]
        )
        tracker = ClipboardTracker(probe=probe, double_copy=False)

        self.assertIsNone(tracker.poll())  # baseline capture on startup
        self.assertIsNone(tracker.poll())  # no change
        fired = tracker.poll()
        self.assertIsNotNone(fired)
        assert fired is not None
        snap, mode = fired
        self.assertEqual(mode, "single_copy")
        self.assertEqual(snap.change_count, 6)
        self.assertEqual(snap.frontmost_app, "Slack")
        self.assertIsNone(tracker.poll())  # unchanged afterwards

    def test_double_copy_requires_two_copies_of_same_text_within_time_window(self) -> None:
        msg = "Remind me to call Dr. Patel tomorrow at 11am"
        probe = FakeProbe(
            [
                ClipboardSnapshot(change_count=1, text="boot", timestamp=100.0),
                # Single copy at t=101.0 -> should only arm, not fire
                ClipboardSnapshot(change_count=2, text=msg, frontmost_app="Messages", timestamp=101.0),
                # Second copy too late (t=103.0, > 0.6s window) -> re-arms, still does not fire
                ClipboardSnapshot(change_count=3, text=msg, frontmost_app="Messages", timestamp=103.0),
                # Rapid second copy within 0.35s (t=103.35) -> FIRES double_copy!
                ClipboardSnapshot(change_count=4, text=msg, frontmost_app="Messages", timestamp=103.35),
            ]
        )
        tracker = ClipboardTracker(probe=probe, double_copy=True, double_copy_window=0.6)

        self.assertIsNone(tracker.poll())  # boot baseline
        self.assertIsNone(tracker.poll())  # first copy arms
        self.assertIsNone(tracker.poll())  # expired window re-arms
        fired = tracker.poll()
        self.assertIsNotNone(fired)
        assert fired is not None
        snap, mode = fired
        self.assertEqual(mode, "double_copy")
        self.assertEqual(snap.text, msg)

    def test_parse_probe_payload_maps_swift_json_into_snapshot(self) -> None:
        raw = json.dumps(
            {
                "change_count": 88,
                "text": "Draft reply to Nisha about Q4 roadmap",
                "types": ["public.utf8-plain-text", "NSStringPboardType"],
                "frontmost_app": "Google Chrome",
                "bundle_id": "com.google.Chrome",
                "timestamp": 1762500000.5,
                "file_paths": ["/Users/pawan/Downloads/report.pdf"],
            }
        )
        snap = parse_probe_payload(raw)
        self.assertEqual(snap.change_count, 88)
        self.assertEqual(snap.frontmost_app, "Google Chrome")
        self.assertEqual(snap.bundle_id, "com.google.Chrome")
        self.assertIn("public.utf8-plain-text", snap.types)
        self.assertEqual(snap.file_paths, ("/Users/pawan/Downloads/report.pdf",))


if __name__ == "__main__":
    unittest.main()

