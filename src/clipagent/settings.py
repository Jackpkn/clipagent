from __future__ import annotations

import json
from pathlib import Path
from typing import Any

VALID_CALENDAR_TARGETS = frozenset({"apple-calendar", "gcal", "both"})

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "paused": False,
    "calendar_target": "apple-calendar",
    "ignored_apps": [],
}


def settings_file_path(state_dir: Path) -> Path:
    return state_dir / "settings.json"


def load_user_settings(state_dir: Path | None = None) -> dict[str, Any]:
    base = dict(DEFAULT_USER_SETTINGS)
    base["ignored_apps"] = []
    root = state_dir or (Path.home() / ".clipagent")
    path = settings_file_path(root)
    if not path.is_file():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if "paused" in raw:
                base["paused"] = bool(raw["paused"])
            cal_t = str(raw.get("calendar_target") or "").lower()
            if cal_t in VALID_CALENDAR_TARGETS:
                base["calendar_target"] = cal_t
            raw_ignored = raw.get("ignored_apps")
            if isinstance(raw_ignored, list):
                base["ignored_apps"] = sorted(
                    {str(a).strip() for a in raw_ignored if str(a).strip()}
                )
    except Exception:
        pass
    return base


def save_user_settings(
    state_dir: Path | None = None,
    *,
    paused: bool | None = None,
    calendar_target: str | None = None,
    ignored_apps: list[str] | None = None,
    ignore_app: str | None = None,
    unignore_app: str | None = None,
    clear_ignored_apps: bool = False,
) -> dict[str, Any]:
    root = state_dir or (Path.home() / ".clipagent")
    current = load_user_settings(root)
    if paused is not None:
        current["paused"] = bool(paused)
    if calendar_target and calendar_target.lower() in VALID_CALENDAR_TARGETS:
        current["calendar_target"] = calendar_target.lower()

    apps_set = {str(a).strip() for a in current.get("ignored_apps", []) if str(a).strip()}
    if clear_ignored_apps:
        apps_set.clear()
    if ignored_apps is not None:
        apps_set = {str(a).strip() for a in ignored_apps if str(a).strip()}
    if ignore_app and ignore_app.strip():
        apps_set.add(ignore_app.strip())
    if unignore_app and unignore_app.strip():
        target_lower = unignore_app.strip().lower()
        apps_set = {a for a in apps_set if a.lower() != target_lower}
    current["ignored_apps"] = sorted(apps_set)

    root.mkdir(parents=True, exist_ok=True)
    settings_file_path(root).write_text(
        json.dumps(current, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return current
