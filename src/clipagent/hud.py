from __future__ import annotations

from pathlib import Path
import subprocess


def default_hud_binary_path() -> Path:
    return Path(__file__).resolve().parents[2] / "bin" / "clipagent-hud"


def spawn_floating_toast(
    title: str,
    subtitle: str,
    *,
    duration: float = 2.4,
    hud_bin: Path | None = None,
) -> bool:
    """Spawns the non-activating Raycast-style floating cursor pill toast asynchronously."""
    target = hud_bin or default_hud_binary_path()
    if not target.is_file():
        return False
    try:
        subprocess.Popen(
            [
                str(target),
                "--toast",
                "--title",
                title[:80],
                "--subtitle",
                subtitle[:140],
                "--duration",
                f"{duration:.1f}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception:
        return False


def prompt_floating_pill(
    *,
    mode: str,
    title: str,
    subtitle: str,
    timeout: float = 30.0,
    hud_bin: Path | None = None,
) -> str | None:
    """Shows the interactive Raycast-style floating cursor action pill and returns choice."""
    target = hud_bin or default_hud_binary_path()
    if not target.is_file():
        return None
    try:
        proc = subprocess.run(
            [
                str(target),
                "--prompt",
                "--mode",
                mode,
                "--title",
                title[:90],
                "--subtitle",
                subtitle[:240],
                "--timeout",
                f"{int(timeout)}",
            ],
            capture_output=True,
            text=True,
            timeout=timeout + 5.0,
            check=False,
        )
        if proc.returncode != 0:
            return "cancel"
        out = (proc.stdout or "").strip().lower()
        if out in {"approve", "draft", "cancel"}:
            return out
        return "cancel"
    except Exception:
        return None
