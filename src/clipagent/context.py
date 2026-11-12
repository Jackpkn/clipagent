from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import Callable

from clipagent.settings import default_state_dir

ScreenCaptureRunner = Callable[[list[str]], int]

_SCREEN_LOOK_CUE_RE = re.compile(
    r"\b(my screen|on screen|this screen|this window|active window|this page|current page|"
    r"what am i looking at|look at this|what's on screen|whats on screen|visible window)\b",
    re.IGNORECASE,
)
_DEICTIC_CONTEXT_CUE_RE = re.compile(
    r"(?:^(?:explain|summarize|tldr|tl;dr|analyze)$|\b(summarize this|explain this|fix this|reply to this|what is this|read this|analyze this)\b)",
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
    root = (state_dir or default_state_dir()).expanduser()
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
