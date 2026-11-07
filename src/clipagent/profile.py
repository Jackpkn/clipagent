from __future__ import annotations

from pathlib import Path


def profile_file_path(state_dir: Path | None = None) -> Path:
    root = state_dir or (Path.home() / ".clipagent")
    return root / "profile.md"


def load_profile_context(state_dir: Path | None = None, *, max_chars: int = 800) -> str:
    """Loads the user's personal style, tone, and scheduling memory from ~/.clipagent/profile.md."""
    path = profile_file_path(state_dir)
    if not path.is_file():
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""
    if len(content) > max_chars:
        return content[: max_chars - 3].rstrip() + "..."
    return content


def save_user_profile(
    state_dir: Path | None = None,
    *,
    name: str = "",
    role: str = "",
    tone: str = "concise, friendly, direct",
    signoff: str = "Best,",
    notes: str = "",
) -> Path:
    path = profile_file_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# ClipAgent Personal Style Memory", ""]
    if name.strip():
        lines.append(f"- Name: {name.strip()}")
    if role.strip():
        lines.append(f"- Role: {role.strip()}")
    if tone.strip():
        lines.append(f"- Writing Tone: {tone.strip()}")
    if signoff.strip():
        clean_signoff = " / ".join(ln.strip() for ln in signoff.strip().splitlines() if ln.strip())
        lines.append(f"- Preferred Sign-off: {clean_signoff}")
    if notes.strip():
        lines.append(f"- Preferences & Notes: {notes.strip()}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
