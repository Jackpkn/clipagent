from __future__ import annotations

from pathlib import Path
import plistlib
import subprocess
from typing import Any

LAUNCH_AGENT_LABEL = "com.clipagent.menubar"


def default_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def plist_file_path(agents_dir: Path | None = None) -> Path:
    return (agents_dir or default_agents_dir()) / f"{LAUNCH_AGENT_LABEL}.plist"


def autostart_status(*, agents_dir: Path | None = None) -> dict[str, Any]:
    target = plist_file_path(agents_dir)
    return {
        "enabled": target.is_file(),
        "label": LAUNCH_AGENT_LABEL,
        "plist_path": str(target),
    }


def enable_autostart(
    *,
    menubar_bin: Path,
    state_dir: Path | None = None,
    agents_dir: Path | None = None,
    run_launchctl: bool = True,
) -> Path:
    root = state_dir or (Path.home() / ".clipagent")
    target = plist_file_path(agents_dir)
    target.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [
            str(menubar_bin.resolve()),
            "--state-dir",
            str(root.expanduser()),
        ],
        "RunAtLoad": True,
        "KeepAlive": False,
        "ProcessType": "Interactive",
    }
    with target.open("wb") as fh:
        plistlib.dump(payload, fh, sort_keys=True)

    if run_launchctl:
        subprocess.run(["/bin/launchctl", "unload", str(target)], capture_output=True, check=False)
        subprocess.run(["/bin/launchctl", "load", str(target)], capture_output=True, check=False)

    return target


def disable_autostart(
    *,
    agents_dir: Path | None = None,
    run_launchctl: bool = True,
) -> bool:
    target = plist_file_path(agents_dir)
    if not target.is_file():
        return False

    if run_launchctl:
        subprocess.run(["/bin/launchctl", "unload", str(target)], capture_output=True, check=False)

    target.unlink(missing_ok=True)
    return True
