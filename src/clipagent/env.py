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
    if not path.is_file():
        return 0

    target = environ if environ is not None else os.environ
    loaded = 0
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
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

