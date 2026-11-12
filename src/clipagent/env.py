from __future__ import annotations

import os
from pathlib import Path
from typing import MutableMapping


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def load_dotenv_file(
    path: Path,
    *,
    environ: MutableMapping[str, str] | None = None,
) -> int:
    """Loads KEY=VALUE lines from a .env file without overriding existing env vars."""
    try:
        if not path.is_file():
            return 0
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return 0

    target = environ if environ is not None else os.environ
    loaded = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in target:
            target[key] = val
            loaded += 1
    return loaded


def load_project_env() -> int:
    count = load_dotenv_file(project_root() / ".env")
    count += load_dotenv_file(Path.home() / ".tori" / ".env")
    count += load_dotenv_file(Path.home() / ".env")
    return count


def mask_api_key(key: str) -> str:
    cleaned = key.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:4]}••••{cleaned[-4:]}"


def upsert_dotenv_vars(
    path: Path,
    updates: dict[str, str | None],
    *,
    environ: MutableMapping[str, str] | None = None,
) -> Path:
    """Create or update KEY=VALUE entries in a local .env file (0600) and optionally sync environ."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines: list[str] = []
    if path.is_file():
        existing_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()

    normalized: dict[str, str | None] = {k.strip(): v for k, v in updates.items() if k.strip()}
    seen_keys: set[str] = set()
    out_lines: list[str] = []

    for raw in existing_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out_lines.append(raw)
            continue
        candidate = stripped[len("export ") :].strip() if stripped.startswith("export ") else stripped
        key = candidate.split("=", 1)[0].strip()
        if key in normalized:
            seen_keys.add(key)
            new_val = normalized[key]
            if new_val is not None and new_val.strip() != "":
                safe_val = new_val.strip().replace("\n", "").replace('"', '\\"')
                out_lines.append(f'{key}="{safe_val}"')
        else:
            out_lines.append(raw)

    for key, new_val in normalized.items():
        if key not in seen_keys and new_val is not None and new_val.strip() != "":
            safe_val = new_val.strip().replace("\n", "").replace('"', '\\"')
            out_lines.append(f'{key}="{safe_val}"')

    path.write_text("\n".join(out_lines).rstrip() + ("\n" if out_lines else ""), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

    if environ is not None:
        for key, new_val in normalized.items():
            if new_val is None or new_val.strip() == "":
                environ.pop(key, None)
            else:
                environ[key] = new_val.strip()
    return path

