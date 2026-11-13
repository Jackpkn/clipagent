from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import time
from typing import Protocol

from clipagent.models import ClipboardSnapshot


class ClipboardProbe(Protocol):
    def read(self) -> ClipboardSnapshot: ...


def parse_probe_payload(raw_json: str) -> ClipboardSnapshot:
    data = json.loads(raw_json)
    return ClipboardSnapshot(
        change_count=int(data.get("change_count", 0)),
        text=str(data.get("text") or ""),
        types=tuple(str(t) for t in (data.get("types") or ())),
        frontmost_app=str(data.get("frontmost_app") or "Unknown"),
        bundle_id=str(data.get("bundle_id") or ""),
        timestamp=float(data.get("timestamp") or time.time()),
        image_path=str(data.get("image_path") or ""),
        image_mime_type=str(data.get("image_mime_type") or ""),
        ocr_text=str(data.get("ocr_text") or ""),
        file_paths=tuple(str(p).strip() for p in (data.get("file_paths") or ()) if str(p).strip()),
    )


def default_probe_binary_path() -> Path:
    return Path(__file__).resolve().parents[2] / "bin" / "clipprobe"


class MacOSPasteboardProbe:
    """Reads macOS NSPasteboard metadata & screenshots via native Swift probe (with pbpaste fallback)."""

    def __init__(self, probe_bin: Path | None = None) -> None:
        self._probe_bin = probe_bin or default_probe_binary_path()
        self._fallback_counter = 0
        self._fallback_last_hash = ""

    def has_native_binary(self) -> bool:
        return self._probe_bin.is_file()

    def read(self) -> ClipboardSnapshot:
        if self.has_native_binary():
            proc = subprocess.run(
                [str(self._probe_bin)],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=True,
            )
            return parse_probe_payload(proc.stdout)

        text_proc = subprocess.run(
            ["/usr/bin/pbpaste"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        text = text_proc.stdout or ""
        digest = hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()
        if digest != self._fallback_last_hash:
            self._fallback_last_hash = digest
            self._fallback_counter += 1

        app_proc = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                'tell application "System Events" to get name of first application process whose frontmost is true',
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        frontmost = (app_proc.stdout or "").strip() or "Unknown"
        return ClipboardSnapshot(
            change_count=self._fallback_counter,
            text=text,
            types=("public.utf8-plain-text",),
            frontmost_app=frontmost,
            bundle_id="",
            timestamp=time.time(),
        )


class ClipboardTracker:
    """Tracks pasteboard changeCount transitions, Cmd+C double-copy gestures, and screenshot copies."""

    def __init__(
        self,
        *,
        probe: ClipboardProbe,
        double_copy: bool = False,
        double_copy_window: float = 1.25,
        image_single_copy: bool = True,
    ) -> None:
        self._probe = probe
        self._double_copy = double_copy
        self._double_copy_window = double_copy_window
        self._image_single_copy = image_single_copy
        self._last_change_count: int | None = None
        self._armed_text: str | None = None
        self._armed_at: float | None = None

    def poll(self) -> tuple[ClipboardSnapshot, str] | None:
        snap = self._probe.read()

        if self._last_change_count is None:
            self._last_change_count = snap.change_count
            return None

        if snap.change_count == self._last_change_count:
            return None

        self._last_change_count = snap.change_count

        # Screenshots (Cmd+Ctrl+Shift+4) are intentional single-shot actions
        if snap.image_path and not snap.text.strip() and self._image_single_copy:
            self._armed_text = None
            self._armed_at = None
            return (snap, "image_copy")

        if not self._double_copy:
            return (snap, "single_copy")

        now = snap.timestamp or time.time()
        if (
            self._armed_text is not None
            and self._armed_at is not None
            and snap.text == self._armed_text
            and (now - self._armed_at) <= self._double_copy_window
        ):
            self._armed_text = None
            self._armed_at = None
            return (snap, "double_copy")

        self._armed_text = snap.text
        self._armed_at = now
        return None
