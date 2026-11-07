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
    )


def default_probe_binary_path() -> Path:
    return Path(__file__).resolve().parents[2] / "bin" / "clipprobe"


class MacOSPasteboardProbe:
    """Reads macOS NSPasteboard metadata via native Swift probe (with pbpaste fallback)."""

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
                timeout=2.0,
                check=True,
            )
            return parse_probe_payload(proc.stdout)

        # Fallback using built-in macOS pbpaste + System Events frontmost app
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
    """Tracks pasteboard changeCount transitions and optional Cmd+C double-copy gestures."""

    def __init__(
        self,
        *,
        probe: ClipboardProbe,
        double_copy: bool = False,
        double_copy_window: float = 0.55,
    ) -> None:
        self._probe = probe
        self._double_copy = double_copy
        self._double_copy_window = double_copy_window
        self._last_change_count: int | None = None
        self._armed_text: str | None = None
        self._armed_at: float | None = None

    def poll(self) -> tuple[ClipboardSnapshot, str] | None:
        snap = self._probe.read()

        # Capture baseline on startup so stale clipboard items don't fire immediately
        if self._last_change_count is None:
            self._last_change_count = snap.change_count
            return None

        if snap.change_count == self._last_change_count:
            return None

        self._last_change_count = snap.change_count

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

