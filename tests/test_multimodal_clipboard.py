import base64
import json
from pathlib import Path
import tempfile
import unittest

from clipagent.clipboard import ClipboardTracker, parse_probe_payload
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ClipboardSnapshot, EnrichedEvent
from clipagent.router import VertexRouterBackend


class _SequenceProbe:
    def __init__(self, snapshots: list[ClipboardSnapshot]) -> None:
        self._snapshots = list(snapshots)
        self._idx = 0

    def read(self) -> ClipboardSnapshot:
        snap = self._snapshots[min(self._idx, len(self._snapshots) - 1)]
        self._idx += 1
        return snap


class MultimodalClipboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.png_path = self.tmp_dir / "screenshot.png"
        # Minimal valid 1x1 PNG header bytes
        self.png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        self.png_path.write_bytes(self.png_bytes)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_probe_payload_maps_image_path_and_mime_type(self) -> None:
        raw = json.dumps(
            {
                "change_count": 12,
                "text": "",
                "types": ["public.png"],
                "frontmost_app": "Preview",
                "image_path": str(self.png_path),
                "image_mime_type": "image/png",
            }
        )
        snap = parse_probe_payload(raw)
        self.assertEqual(snap.image_path, str(self.png_path))
        self.assertEqual(snap.image_mime_type, "image/png")

    def test_gatekeeper_allows_screenshot_images_while_blocking_concealed_and_duplicates(self) -> None:
        gate = Gatekeeper()
        img_snap = ClipboardSnapshot(
            change_count=2,
            text="",
            types=("public.png",),
            frontmost_app="Chrome",
            image_path=str(self.png_path),
            image_mime_type="image/png",
        )
        first = gate.evaluate(img_snap)
        self.assertTrue(first.allowed)
        self.assertEqual(first.reason, "passed_image")

        # Duplicate screenshot bytes blocked
        second = gate.evaluate(img_snap)
        self.assertFalse(second.allowed)
        self.assertEqual(second.reason, "duplicate")

        # Concealed image blocked
        concealed = ClipboardSnapshot(
            change_count=3,
            text="",
            types=("public.png", "org.nspasteboard.ConcealedType"),
            frontmost_app="1Password",
            image_path=str(self.png_path),
        )
        self.assertFalse(gate.evaluate(concealed).allowed)

    def test_tracker_triggers_immediately_on_single_screenshot_even_in_double_copy_mode(self) -> None:
        baseline = ClipboardSnapshot(change_count=1, text="old", timestamp=10.0)
        screenshot = ClipboardSnapshot(
            change_count=2,
            text="",
            types=("public.png",),
            image_path=str(self.png_path),
            image_mime_type="image/png",
            timestamp=11.0,
        )
        tracker = ClipboardTracker(
            probe=_SequenceProbe([baseline, screenshot]),
            double_copy=True,
            image_single_copy=True,
        )
        self.assertIsNone(tracker.poll())  # baseline
        polled = tracker.poll()
        self.assertIsNotNone(polled)
        assert polled is not None
        snap, mode = polled
        self.assertEqual(mode, "image_copy")
        self.assertEqual(snap.image_path, str(self.png_path))

    def test_vertex_router_embeds_inline_png_base64_and_profile_style_memory(self) -> None:
        backend = VertexRouterBackend(model="gemini-4-argon", api_key="test-key")
        event = EnrichedEvent(
            snapshot=ClipboardSnapshot(
                change_count=5,
                text="",
                types=("public.png",),
                frontmost_app="Chrome",
                image_path=str(self.png_path),
                image_mime_type="image/png",
            ),
            screen_context="[Chrome] Conference Flyer",
            trigger_mode="image_copy",
            profile_context="Name: Pawan | Sign-off: Best, Pawan",
        )
        body = json.loads(backend._build_event_request_body(event).decode("utf-8"))
        parts = body["contents"][0]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0]["inlineData"]["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(parts[0]["inlineData"]["data"]), self.png_bytes)
        self.assertIn("Name: Pawan", parts[1]["text"])


if __name__ == "__main__":
    unittest.main()
