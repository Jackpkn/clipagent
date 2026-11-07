import unittest

from clipagent.models import ClipboardSnapshot
from clipagent.context import ScreenpipeContextStitcher


class ScreenpipeContextStitcherTests(unittest.TestCase):
    def test_stitches_recent_screenpipe_ocr_frames_and_caps_length(self) -> None:
        fake_response = {
            "data": [
                {
                    "type": "OCR",
                    "content": {
                        "app_name": "Slack",
                        "window_name": "#finance-ops — Rahul Verma (rahul@acme.io)",
                        "text": "Rahul Verma (rahul@acme.io): Hey Pawan, could you send him the Q4 deck by Friday?",
                    },
                },
                {
                    "type": "OCR",
                    "content": {
                        "app_name": "Slack",
                        "window_name": "#finance-ops — Rahul Verma (rahul@acme.io)",
                        # Duplicate frame should be deduplicated
                        "text": "Rahul Verma (rahul@acme.io): Hey Pawan, could you send him the Q4 deck by Friday?",
                    },
                },
            ]
        }
        stitcher = ScreenpipeContextStitcher(fetcher=lambda _limit: fake_response, max_chars=240)
        snap = ClipboardSnapshot(
            change_count=20,
            text="could you send him the Q4 deck by Friday?",
            frontmost_app="Slack",
            timestamp=2000.0,
        )
        enriched = stitcher.enrich(snap, trigger_mode="double_copy")

        self.assertEqual(enriched.trigger_mode, "double_copy")
        self.assertIn("rahul@acme.io", enriched.screen_context)
        self.assertLessEqual(len(enriched.screen_context), 240)
        # Ensure duplicate frame only appeared once
        self.assertEqual(enriched.screen_context.count("rahul@acme.io"), 2)

    def test_degrades_cleanly_to_empty_context_when_screenpipe_is_offline(self) -> None:
        def failing_fetcher(_limit: int) -> dict:
            raise TimeoutError("Screenpipe daemon not running on localhost:3030")

        stitcher = ScreenpipeContextStitcher(fetcher=failing_fetcher)
        snap = ClipboardSnapshot(
            change_count=21,
            text="Remind me to renew the domain before Monday",
            frontmost_app="Safari",
            timestamp=2001.0,
        )
        enriched = stitcher.enrich(snap)
        self.assertEqual(enriched.screen_context, "")
        self.assertEqual(enriched.snapshot.text, "Remind me to renew the domain before Monday")


if __name__ == "__main__":
    unittest.main()

