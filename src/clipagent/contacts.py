from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Callable

CommandRunner = Callable[[list[str]], tuple[int, str]]

_EMAIL_EXTRACT_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RECIPIENT_HINT_RE = re.compile(
    r"\b(?i:email|mail|reply to|follow up with|write to|send (?:[\w\s]{1,25} )?to)\s+"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b"
)
_STOPWORDS = frozenset({"The", "This", "That", "Me", "Him", "Her", "Them", "Now", "Today", "Tomorrow"})


def _escape_applescript(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _default_runner(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=4.0,
        check=False,
    )
    return (proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip())


def extract_recipient_hint(text: str) -> str:
    """Extracts a likely capitalized person name after email/reply verbs when no email is given."""
    match = _RECIPIENT_HINT_RE.search(text or "")
    if not match:
        return ""
    candidate = match.group(1).strip()
    first_word = candidate.split()[0]
    if first_word in _STOPWORDS:
        return ""
    return candidate


class ContactResolver:
    """Resolves person names to email addresses via ~/.clipagent/contacts.json and macOS Contacts.app."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        command_runner: CommandRunner = _default_runner,
        macos_contacts: bool = True,
    ) -> None:
        self._state_dir = state_dir or (Path.home() / ".clipagent")
        self._runner = command_runner
        self._macos_contacts = macos_contacts

    @property
    def contacts_file(self) -> Path:
        return self._state_dir / "contacts.json"

    def list_aliases(self) -> dict[str, str]:
        if not self.contacts_file.is_file():
            return {}
        try:
            raw = json.loads(self.contacts_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items()}
        except Exception:
            pass
        return {}

    def add_alias(self, name: str, email: str) -> None:
        clean_name = " ".join(name.strip().split())
        found = _EMAIL_EXTRACT_RE.search(email.strip())
        if not clean_name or not found:
            raise ValueError(f"Invalid contact name '{name}' or email '{email}'")
        aliases = self.list_aliases()
        aliases[clean_name] = found.group(0)
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self.contacts_file.write_text(
            json.dumps(aliases, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def resolve(self, query: str) -> str:
        cleaned = (query or "").strip()
        if not cleaned:
            return ""

        direct = _EMAIL_EXTRACT_RE.search(cleaned)
        if direct:
            return direct.group(0)

        aliases = self.list_aliases()
        lowered = cleaned.lower()

        # 1. Exact case-insensitive alias match
        for name, addr in aliases.items():
            if name.lower() == lowered:
                return addr

        # 2. First-name / token prefix match against local aliases
        partial_matches = [
            addr
            for name, addr in aliases.items()
            if lowered in {part.lower() for part in name.split()} or name.lower().startswith(lowered + " ")
        ]
        if len(partial_matches) == 1:
            return partial_matches[0]

        # 3. Query macOS Contacts.app if enabled
        if self._macos_contacts:
            escaped = _escape_applescript(cleaned)
            script = (
                'tell application "Contacts"\n'
                f'  set matchedPeople to every person whose name contains "{escaped}"\n'
                "  if (count of matchedPeople) > 0 then\n"
                "    set theEmails to value of emails of item 1 of matchedPeople\n"
                "    if (count of theEmails) > 0 then\n"
                "      return item 1 of theEmails\n"
                "    end if\n"
                "  end if\n"
                '  return ""\n'
                "end tell"
            )
            try:
                code, out = self._runner(["/usr/bin/osascript", "-e", script])
                if code == 0 and out:
                    found = _EMAIL_EXTRACT_RE.search(out)
                    if found:
                        return found.group(0)
            except Exception:
                return ""

        return ""
