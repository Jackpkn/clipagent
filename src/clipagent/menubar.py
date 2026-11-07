from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any

from clipagent.actions import (
    VALID_CALENDAR_TARGETS,
    VALID_EMAIL_TARGETS,
    VALID_ISSUE_TARGETS,
)

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "paused": False,
    "email_target": "apple-mail",
    "calendar_target": "apple-calendar",
    "issue_target": "github",
    "github_repo": "",
    "linear_team": "",
}


def default_menubar_binary_path() -> Path:
    return Path(__file__).resolve().parents[2] / "bin" / "clipagent-menubar"


def settings_file_path(state_dir: Path) -> Path:
    return state_dir / "settings.json"


def load_user_settings(state_dir: Path | None = None) -> dict[str, Any]:
    base = dict(DEFAULT_USER_SETTINGS)
    root = state_dir or (Path.home() / ".clipagent")
    path = settings_file_path(root)
    if not path.is_file():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if "paused" in raw:
                base["paused"] = bool(raw["paused"])
            email_t = str(raw.get("email_target") or "").lower()
            if email_t in VALID_EMAIL_TARGETS:
                base["email_target"] = email_t
            cal_t = str(raw.get("calendar_target") or "").lower()
            if cal_t in VALID_CALENDAR_TARGETS:
                base["calendar_target"] = cal_t
            issue_t = str(raw.get("issue_target") or "").lower()
            if issue_t in VALID_ISSUE_TARGETS:
                base["issue_target"] = issue_t
            if "github_repo" in raw:
                base["github_repo"] = str(raw.get("github_repo") or "")
            if "linear_team" in raw:
                base["linear_team"] = str(raw.get("linear_team") or "")
    except Exception:
        pass
    return base


def save_user_settings(
    state_dir: Path | None = None,
    *,
    paused: bool | None = None,
    email_target: str | None = None,
    calendar_target: str | None = None,
    issue_target: str | None = None,
    github_repo: str | None = None,
    linear_team: str | None = None,
) -> dict[str, Any]:
    root = state_dir or (Path.home() / ".clipagent")
    current = load_user_settings(root)
    if paused is not None:
        current["paused"] = bool(paused)
    if email_target and email_target.lower() in VALID_EMAIL_TARGETS:
        current["email_target"] = email_target.lower()
    if calendar_target and calendar_target.lower() in VALID_CALENDAR_TARGETS:
        current["calendar_target"] = calendar_target.lower()
    if issue_target and issue_target.lower() in VALID_ISSUE_TARGETS:
        current["issue_target"] = issue_target.lower()
    if github_repo is not None:
        current["github_repo"] = github_repo.strip()
    if linear_team is not None:
        current["linear_team"] = linear_team.strip()

    root.mkdir(parents=True, exist_ok=True)
    settings_file_path(root).write_text(
        json.dumps(current, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return current


def launch_menubar_app(
    *,
    state_dir: Path,
    foreground: bool = False,
    no_spawn: bool = False,
    binary_path: Path | None = None,
) -> int:
    target = binary_path or default_menubar_binary_path()
    if not target.is_file():
        raise RuntimeError(
            f"Menu bar binary not found at {target}. Compile with: "
            "/usr/bin/swiftc -O native/menubar.swift -o bin/clipagent-menubar"
        )

    cmd = [str(target), "--state-dir", str(state_dir)]
    if no_spawn:
        cmd.append("--no-spawn")

    if foreground:
        return subprocess.call(cmd)

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    print(f"ClipAgent Menu Bar launched (pid={proc.pid}). Look for 📋 in your macOS top bar.")
    return 0
