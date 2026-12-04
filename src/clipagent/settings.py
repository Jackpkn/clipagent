from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any

DEFAULT_STATE_DIR_STR = "~/.tori"
_SETTINGS_LOCK = threading.RLock()
VALID_CALENDAR_TARGETS = frozenset({"apple-calendar", "gcal", "both"})
VALID_BACKENDS = frozenset({"auto", "vertex", "gemini", "ollama", "rules"})

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "paused": False,
    "calendar_target": "apple-calendar",
    "ignored_apps": [],
    "preferred_backend": "auto",
    "preferred_model": "",
    "autofill_enabled": True,
    "autofill_learn_prompts": True,
    "autofill_muted_apps": [],
}


def default_state_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".tori"


def migrate_legacy_state_dir_if_needed(state_dir: Path, *, home: Path | None = None) -> None:
    base_home = (home or Path.home()).expanduser()
    try:
        target = state_dir.expanduser().resolve()
        canonical_tori = (base_home / ".tori").resolve()
        legacy_dir = (base_home / ".clipagent").resolve()
    except OSError:
        return
    if target != canonical_tori or not legacy_dir.is_dir():
        return
    try:
        target.mkdir(parents=True, exist_ok=True)
        for src in legacy_dir.iterdir():
            if not src.is_file():
                continue
            if src.suffix not in {".json", ".jsonl"}:
                continue
            dst = target / src.name
            if not dst.exists():
                shutil.copy2(src, dst)
    except OSError:
        pass


def settings_file_path(state_dir: Path) -> Path:
    return state_dir / "settings.json"


def load_user_settings(state_dir: Path | None = None) -> dict[str, Any]:
    with _SETTINGS_LOCK:
        return _load_user_settings_unlocked(state_dir)


def _load_user_settings_unlocked(state_dir: Path | None = None) -> dict[str, Any]:
    base = dict(DEFAULT_USER_SETTINGS)
    base["ignored_apps"] = []
    base["autofill_muted_apps"] = []
    root = (state_dir or default_state_dir()).expanduser()
    migrate_legacy_state_dir_if_needed(root)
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
            pref_b = str(raw.get("preferred_backend") or "").strip().lower()
            if pref_b in VALID_BACKENDS:
                base["preferred_backend"] = pref_b
            pref_m = str(raw.get("preferred_model") or "").strip()
            if pref_m:
                base["preferred_model"] = pref_m
            if "autofill_enabled" in raw:
                base["autofill_enabled"] = bool(raw["autofill_enabled"])
            if "autofill_learn_prompts" in raw:
                base["autofill_learn_prompts"] = bool(raw["autofill_learn_prompts"])
            raw_af_muted = raw.get("autofill_muted_apps")
            if isinstance(raw_af_muted, list):
                base["autofill_muted_apps"] = sorted(
                    {str(a).strip() for a in raw_af_muted if str(a).strip()}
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
    preferred_backend: str | None = None,
    preferred_model: str | None = None,
    autofill_enabled: bool | None = None,
    autofill_learn_prompts: bool | None = None,
    autofill_muted_apps: list[str] | None = None,
    mute_autofill_app: str | None = None,
    unmute_autofill_app: str | None = None,
    clear_autofill_muted_apps: bool = False,
) -> dict[str, Any]:
    with _SETTINGS_LOCK:
        root = (state_dir or default_state_dir()).expanduser()
        migrate_legacy_state_dir_if_needed(root)
        current = _load_user_settings_unlocked(root)
        if paused is not None:
            current["paused"] = bool(paused)
        if calendar_target and calendar_target.lower() in VALID_CALENDAR_TARGETS:
            current["calendar_target"] = calendar_target.lower()
        if preferred_backend is not None:
            cand = preferred_backend.strip().lower()
            current["preferred_backend"] = cand if cand in VALID_BACKENDS else "auto"
        if preferred_model is not None:
            current["preferred_model"] = preferred_model.strip()
        if autofill_enabled is not None:
            current["autofill_enabled"] = bool(autofill_enabled)
        if autofill_learn_prompts is not None:
            current["autofill_learn_prompts"] = bool(autofill_learn_prompts)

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

        af_muted_set = {
            str(a).strip() for a in current.get("autofill_muted_apps", []) if str(a).strip()
        }
        if clear_autofill_muted_apps:
            af_muted_set.clear()
        if autofill_muted_apps is not None:
            af_muted_set = {str(a).strip() for a in autofill_muted_apps if str(a).strip()}
        if mute_autofill_app and mute_autofill_app.strip():
            af_muted_set.add(mute_autofill_app.strip())
        if unmute_autofill_app and unmute_autofill_app.strip():
            target_lower = unmute_autofill_app.strip().lower()
            af_muted_set = {a for a in af_muted_set if a.lower() != target_lower}
        current["autofill_muted_apps"] = sorted(af_muted_set)

        root.mkdir(parents=True, exist_ok=True)
        target = settings_file_path(root)
        payload = json.dumps(current, indent=2, sort_keys=True) + "\n"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(root),
                prefix=".settings.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                fh.write(payload)
                tmp_path = fh.name
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        return current
