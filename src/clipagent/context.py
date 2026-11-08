from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Any, Callable
import urllib.parse
import urllib.request

from clipagent.models import ClipboardSnapshot, EnrichedEvent
from clipagent.profile import load_profile_context

ScreenpipeFetcher = Callable[[int], dict[str, Any]]
ScreenCaptureRunner = Callable[[list[str]], int]

_SCREEN_LOOK_CUE_RE = re.compile(
    r"\b(my screen|on screen|this screen|this window|active window|this page|current page|"
    r"what am i looking at|look at this|what's on screen|whats on screen|visible window)\b",
    re.IGNORECASE,
)
_DEICTIC_CONTEXT_CUE_RE = re.compile(
    r"\b(summarize this|explain this|fix this|reply to this|what is this|read this|analyze this)\b",
    re.IGNORECASE,
)


def should_auto_capture_screen(instruction: str, *, has_explicit_context: bool) -> bool:
    """Return True if the user's prompt asks to inspect the screen or references 'this' without clipboard context."""
    text = instruction.strip()
    if not text:
        return False
    if _SCREEN_LOOK_CUE_RE.search(text):
        return True
    if not has_explicit_context and _DEICTIC_CONTEXT_CUE_RE.search(text):
        return True
    return False


def _default_screencapture_runner(cmd: list[str]) -> int:
    proc = subprocess.run(cmd, capture_output=True, timeout=5.0, check=False)
    return proc.returncode


def capture_active_screen_image(
    state_dir: Path | None = None,
    *,
    runner: ScreenCaptureRunner | None = None,
) -> str:
    """Capture a silent macOS screenshot of the current screen for zero-copy vision routing."""
    root = (state_dir or (Path.home() / ".clipagent")).expanduser()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    out_path = root / "screen_look.png"
    exec_runner = runner or _default_screencapture_runner
    try:
        rc = exec_runner(["/usr/sbin/screencapture", "-x", str(out_path)])
    except Exception:
        return ""
    if rc == 0 and out_path.is_file():
        return str(out_path)
    return ""



def default_screenpipe_fetcher(
    limit: int = 3,
    *,
    base_url: str = "http://127.0.0.1:3030",
    timeout: float = 0.6,
) -> dict[str, Any]:
    params = urllib.parse.urlencode({"content_type": "ocr", "limit": str(limit)})
    url = f"{base_url.rstrip('/')}/search?{params}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class ScreenpipeContextStitcher:
    """Attaches recent Screenpipe OCR/window context and user style memory around a clipboard event."""

    def __init__(
        self,
        *,
        fetcher: ScreenpipeFetcher = default_screenpipe_fetcher,
        state_dir: Path | None = None,
        limit: int = 3,
        max_chars: int = 600,
    ) -> None:
        self._fetcher = fetcher
        self._state_dir = state_dir
        self._limit = limit
        self._max_chars = max_chars

    def enrich(
        self,
        snapshot: ClipboardSnapshot,
        *,
        trigger_mode: str = "single_copy",
    ) -> EnrichedEvent:
        profile_ctx = load_profile_context(self._state_dir)
        try:
            payload = self._fetcher(self._limit)
        except Exception:
            return EnrichedEvent(
                snapshot=snapshot,
                screen_context="",
                trigger_mode=trigger_mode,
                profile_context=profile_ctx,
            )

        seen: set[str] = set()
        snippets: list[str] = []

        for item in payload.get("data", []) or []:
            content = item.get("content") or {}
            app_name = " ".join(str(content.get("app_name") or "").split())
            win_name = " ".join(str(content.get("window_name") or "").split())
            ocr_text = " ".join(str(content.get("text") or "").split())
            if not ocr_text and not win_name:
                continue

            entry = f"[{app_name} | {win_name}] {ocr_text}".strip()
            if entry in seen:
                continue
            seen.add(entry)
            snippets.append(entry)

        combined = "\n".join(snippets)
        if len(combined) > self._max_chars:
            combined = combined[: self._max_chars - 3].rstrip() + "..."

        return EnrichedEvent(
            snapshot=snapshot,
            screen_context=combined,
            trigger_mode=trigger_mode,
            profile_context=profile_ctx,
        )
