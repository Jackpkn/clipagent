"""Safe first-class local file tools (list, read, write, edit) for Tori's agent loop.

Enforces strict sensitive-path guardrails (blocking .env, ~/.ssh, credentials, system dirs)
and saves lightweight undo backups before overwriting/editing existing files.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable

from clipagent.clipboard import default_probe_binary_path
from clipagent.settings import default_state_dir

_SENSITIVE_NAME_RE = re.compile(
    r"(?:^\.env(?:\..+)?$|id_rsa|id_ed25519|id_ecdsa|\.pem$|\.p12$|\.key$|keychain|"
    r"credentials\.json$|application_default_credentials\.json$|auth_token$|brain\.token$)",
    re.IGNORECASE,
)

_BLOCKED_SYSTEM_PREFIXES = (
    "/System",
    "/etc",
    "/private/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/var/db",
    "/Library/Keychains",
)

_SKIP_LIST_DIRS = frozenset(
    {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build"}
)


def is_sensitive_or_system_path(path: Path) -> str | None:
    """Return a denial reason if reading/writing this path is unsafe, else None."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    path_str = str(resolved)

    for prefix in _BLOCKED_SYSTEM_PREFIXES:
        if path_str == prefix or path_str.startswith(prefix + "/"):
            return f"Access blocked for system path: {path_str}"

    home = Path.home().resolve()
    ssh_dir = home / ".ssh"
    aws_dir = home / ".aws"
    gnupg_dir = home / ".gnupg"
    keychains_dir = home / "Library" / "Keychains"
    for protected in (ssh_dir, aws_dir, gnupg_dir, keychains_dir):
        if resolved == protected or protected in resolved.parents:
            return f"Access blocked for sensitive credential directory: {protected}"

    if _SENSITIVE_NAME_RE.search(resolved.name):
        return f"Access blocked for sensitive credential/secret file: {resolved.name}"

    return None


def resolve_user_path(raw_path: str, *, default_base: Path | None = None) -> Path:
    cleaned = (raw_path or "").strip()
    if not cleaned:
        raise ValueError("Path cannot be empty")
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        base = default_base or Path.cwd()
        candidate = base / candidate
    return candidate.resolve()


def _backup_existing_file(path: Path, *, state_dir: Path | None = None) -> str | None:
    if not path.is_file():
        return None
    try:
        backup_root = (state_dir or default_state_dir()) / "file_backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = backup_root / f"{stamp}_{path.name}.bak"
        shutil.copy2(path, dest)
        return str(dest)
    except OSError:
        return None


def tool_list_files(
    directory: str = ".",
    *,
    pattern: str = "",
    limit: int = 40,
    default_base: Path | None = None,
) -> dict[str, Any]:
    target = resolve_user_path(directory or ".", default_base=default_base)
    denial = is_sensitive_or_system_path(target)
    if denial:
        return {"ok": False, "error": denial}
    if not target.exists():
        return {"ok": False, "error": f"Directory not found: {target}"}
    if not target.is_dir():
        return {"ok": False, "error": f"Not a directory: {target}"}

    needle = pattern.strip().lower()
    entries: list[dict[str, Any]] = []
    max_items = max(1, min(int(limit), 100))

    try:
        children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    for child in children:
        if child.name in _SKIP_LIST_DIRS:
            continue
        if is_sensitive_or_system_path(child):
            continue
        if needle and needle not in child.name.lower():
            continue
        try:
            st = child.stat()
            size = st.st_size if child.is_file() else 0
        except OSError:
            size = 0
        entries.append(
            {
                "name": child.name,
                "path": str(child),
                "type": "dir" if child.is_dir() else "file",
                "size_bytes": size,
            }
        )
        if len(entries) >= max_items:
            break

    return {"ok": True, "directory": str(target), "count": len(entries), "entries": entries}


def _extract_pdf_via_clipprobe(target: Path) -> tuple[str, int] | None:
    probe = default_probe_binary_path()
    if probe is None or not probe.is_file():
        return None
    try:
        proc = subprocess.run(
            [str(probe), "--read-pdf", str(target)],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parsed = json.loads(proc.stdout.strip())
        if isinstance(parsed, dict) and not parsed.get("error"):
            return str(parsed.get("text") or ""), int(parsed.get("page_count") or 0)
    except Exception:
        return None
    return None


def tool_read_file(
    path: str,
    *,
    start_line: int = 1,
    end_line: int = 200,
    default_base: Path | None = None,
) -> dict[str, Any]:
    target = resolve_user_path(path, default_base=default_base)
    denial = is_sensitive_or_system_path(target)
    if denial:
        return {"ok": False, "error": denial}
    if not target.is_file():
        return {"ok": False, "error": f"File not found: {target}"}

    file_format = "text"
    page_count: int | None = None
    if target.suffix.lower() == ".pdf":
        extracted = _extract_pdf_via_clipprobe(target)
        if extracted is None:
            return {"ok": False, "error": f"Unable to extract text from PDF: {target}"}
        raw, page_count = extracted
        file_format = "pdf"
    else:
        try:
            raw = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"ok": False, "error": str(exc)}

    lines = raw.splitlines()
    total = len(lines)
    s = max(1, int(start_line))
    e = min(total, max(s, int(end_line)))
    excerpt = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))
    if len(excerpt) > 12000:
        excerpt = excerpt[:12000] + "\n...[truncated]"

    res: dict[str, Any] = {
        "ok": True,
        "path": str(target),
        "format": file_format,
        "total_lines": total,
        "showing": f"{s}-{e}" if total else "0-0",
        "content": excerpt,
    }
    if page_count is not None:
        res["page_count"] = page_count
    return res


def tool_write_file(
    path: str,
    content: str,
    *,
    overwrite: bool = True,
    append: bool = False,
    default_base: Path | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    target = resolve_user_path(path, default_base=default_base)
    denial = is_sensitive_or_system_path(target)
    if denial:
        return {"ok": False, "error": denial}
    if target.exists() and target.is_dir():
        return {"ok": False, "error": f"Cannot write to directory path: {target}"}
    if target.exists() and not overwrite and not append:
        return {"ok": False, "error": f"File already exists and overwrite=False: {target}"}

    backup_path = _backup_existing_file(target, state_dir=state_dir)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if append:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(content)
            mode = "appended"
        else:
            target.write_text(content, encoding="utf-8")
            mode = "overwritten" if backup_path else "created"
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "status": mode,
        "path": str(target),
        "bytes_written": len(content.encode("utf-8")),
        "backup_path": backup_path,
    }


def tool_edit_file(
    path: str,
    target_text: str,
    replacement: str,
    *,
    default_base: Path | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    target = resolve_user_path(path, default_base=default_base)
    denial = is_sensitive_or_system_path(target)
    if denial:
        return {"ok": False, "error": denial}
    if not target.is_file():
        return {"ok": False, "error": f"File not found: {target}"}
    if not target_text:
        return {"ok": False, "error": "target_text cannot be empty"}

    try:
        existing = target.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    occurrences = existing.count(target_text)
    if occurrences == 0:
        return {"ok": False, "error": "target_text not found in file; read the file first to match exact text."}

    backup_path = _backup_existing_file(target, state_dir=state_dir)
    updated = existing.replace(target_text, replacement)
    try:
        target.write_text(updated, encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "status": "edited",
        "path": str(target),
        "replacements": occurrences,
        "backup_path": backup_path,
    }


def tool_find_files(
    query: str,
    *,
    directory: str = "",
    limit: int = 12,
    default_base: Path | None = None,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Find local files/docs/PDFs across macOS via Spotlight (`mdfind`) with shallow filename fallback."""
    clean_q = (query or "").strip()
    if not clean_q:
        return {"ok": False, "error": "query is required"}
    max_items = max(1, min(int(limit), 30))

    if directory.strip():
        root = resolve_user_path(directory, default_base=default_base)
        denial = is_sensitive_or_system_path(root)
        if denial:
            return {"ok": False, "error": denial}
        roots = [root] if root.is_dir() else []
    else:
        home = Path.home()
        cand = [home / "Documents", home / "Downloads", home / "Desktop"]
        if default_base is not None:
            cand.insert(0, default_base.resolve())
        roots = [r for r in dict.fromkeys(cand) if r.is_dir()]

    found: dict[Path, float] = {}
    only_args = [arg for r in roots for arg in ("-onlyin", str(r))]
    if runner is not None or Path("/usr/bin/mdfind").is_file():
        cmd = ["/usr/bin/mdfind", *only_args, clean_q]
        try:
            if runner is not None:
                rc, out = runner(cmd)
            else:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3.0, check=False)
                rc, out = proc.returncode, proc.stdout or ""
            if rc == 0:
                for line in out.splitlines():
                    p = Path(line.strip())
                    if p.is_file() and not is_sensitive_or_system_path(p):
                        try:
                            found[p.resolve()] = p.stat().st_mtime
                        except OSError:
                            continue
        except Exception:
            pass

    if len(found) < max_items:
        tokens = [t for t in re.split(r"[\s\-_.,/]+", clean_q.lower()) if len(t) >= 2]
        for r in roots:
            r_str = str(r)
            for dirpath, dirnames, filenames in os.walk(r_str):
                depth = 0 if dirpath == r_str else os.path.relpath(dirpath, r_str).count(os.sep) + 1
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in _SKIP_LIST_DIRS and depth < 4]
                for fn in filenames:
                    if fn.startswith("."):
                        continue
                    low = fn.lower()
                    if tokens and not all(t in low for t in tokens):
                        continue
                    p = Path(dirpath) / fn
                    if is_sensitive_or_system_path(p):
                        continue
                    try:
                        rp = p.resolve()
                        if rp not in found:
                            found[rp] = rp.stat().st_mtime
                    except OSError:
                        continue

    ranked = sorted(found.items(), key=lambda kv: kv[1], reverse=True)[:max_items]
    files = [
        {
            "name": p.name,
            "path": str(p),
            "size_bytes": p.stat().st_size if p.is_file() else 0,
            "modified": datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
        }
        for p, mtime in ranked
    ]
    return {"ok": True, "query": clean_q, "count": len(files), "files": files}
