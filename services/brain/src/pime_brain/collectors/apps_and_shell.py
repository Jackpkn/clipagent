"""Frontmost application bundle observer and ~/.zsh_history incremental tailer."""

from collections.abc import Callable
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
from typing import Any

from pime_brain.models import EventIn
from pime_brain.scrubber import scrub_secrets

logger = logging.getLogger(__name__)

DEFAULT_BLOCKED_APP_NAMES: frozenset[str] = frozenset({
    "1Password",
    "1Password 7",
    "Bitwarden",
    "Keychain Access",
    "Passwords",
})

DEFAULT_BLOCKED_BUNDLE_IDS: frozenset[str] = frozenset({
    "com.agilebits.onepassword7",
    "com.1password.1password",
    "com.bitwarden.desktop",
    "com.apple.keychainaccess",
    "com.apple.Passwords",
})

BLOCKED_NAME_SUBSTRINGS: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keychain access",
    "keychainaccess",
    "passwords",
)

EXTENDED_HISTORY_RE = re.compile(r"^:\s*(\d+):(\d+);(.*)$", re.DOTALL)


def default_frontmost_app_probe() -> tuple[str, str] | None:
    """Queries frontmost application on macOS via lsappinfo without Accessibility permissions.

    This probe is macOS-specific (relies on LaunchServices / lsappinfo). Returns None cleanly
    on non-macOS platforms, in headless/sandbox environments, or on command failure.
    Never scrapes window titles. Uses safe subprocess execution with short timeouts.
    Returns (app_name, bundle_id) or None if no app is active or command fails.
    """
    try:
        res = subprocess.run(
            ["lsappinfo", "front"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode != 0:
            return None

        stdout = res.stdout.strip()
        if not stdout or "[ NULL ]" in stdout:
            return None

        # Extract app name from quotes: e.g. ASN:0x0-0x12345: "Visual Studio Code"
        name_match = re.search(r'"([^"]+)"', stdout)
        # Extract ASN: e.g. ASN:0x0-0x12345 or [0x0,0x12345]
        asn_match = re.search(r'(?:ASN:)?(\[?0x[0-9a-fA-F]+(?:-[0-9a-fA-F]+|,[0-9a-fA-F]+)?\]?)', stdout)

        app_name = name_match.group(1) if name_match else None
        target = asn_match.group(1) if asn_match else app_name

        if not target and not app_name:
            return None

        bundle_id = ""
        if target:
            info_res = subprocess.run(
                ["lsappinfo", "info", "-only", "bundleid", target],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if info_res.returncode == 0:
                bundle_match = re.search(
                    r'(?:"?CFBundleIdentifier"?|"?bundleid"?)\s*=\s*"([^"]+)"',
                    info_res.stdout,
                    re.IGNORECASE,
                )
                if bundle_match:
                    bundle_id = bundle_match.group(1)

        resolved_name = app_name or bundle_id or "Unknown"
        return (resolved_name, bundle_id)
    except Exception as exc:
        logger.debug("default_frontmost_app_probe failed: %s", exc)
        return None


class FrontmostAppMonitor:
    """Monitors frontmost application transitions with dwell gating and password manager filtering."""

    def __init__(
        self,
        probe_fn: Callable[[], tuple[str, str] | str | None] = default_frontmost_app_probe,
        blocked_apps: frozenset[str] | set[str] = DEFAULT_BLOCKED_APP_NAMES,
        blocked_bundle_ids: frozenset[str] | set[str] = DEFAULT_BLOCKED_BUNDLE_IDS,
        emit_fn: Callable[[EventIn], None] | None = None,
        now_fn: Callable[[], float] = time.time,
        min_dwell_seconds: float = 0.0,
    ) -> None:
        self.probe_fn = probe_fn
        self.blocked_apps = frozenset(a.lower() for a in blocked_apps)
        self.blocked_bundle_ids = frozenset(b.lower() for b in blocked_bundle_ids)
        self.emit_fn = emit_fn
        self.now_fn = now_fn
        self.min_dwell_seconds = max(0.0, float(min_dwell_seconds))

        self._lock = threading.Lock()
        self._current_app: str | None = None
        self._current_bundle: str = ""
        self._start_time: float = 0.0

    def _is_blocked(self, app_name: str, bundle_id: str) -> bool:
        name_lower = app_name.lower().strip()
        bundle_lower = bundle_id.lower().strip()

        # Check exact lowercase matches
        if name_lower in self.blocked_apps or bundle_lower in self.blocked_bundle_ids:
            return True

        # Check blocked substring keywords
        for sub in BLOCKED_NAME_SUBSTRINGS:
            if sub in name_lower or sub in bundle_lower:
                return True

        return False

    def poll(self) -> bool:
        """Polls frontmost app and emits a dwell event if focus switched away from an allowed app."""
        try:
            probe_result = self.probe_fn()
        except Exception as exc:
            logger.debug("Error calling probe_fn: %s", exc)
            probe_result = None

        new_app: str | None = None
        new_bundle: str = ""

        if probe_result is not None:
            if isinstance(probe_result, tuple):
                new_app = probe_result[0]
                new_bundle = probe_result[1] if len(probe_result) > 1 else ""
            elif isinstance(probe_result, str):
                new_app = probe_result
                new_bundle = ""

        if new_app and self._is_blocked(new_app, new_bundle):
            new_app = None
            new_bundle = ""

        with self._lock:
            # If same app is still focused, dwell continues
            if new_app == self._current_app:
                return False

            emitted = False
            now = self.now_fn()

            # Switch away from prior active app
            if self._current_app is not None:
                dwell = max(0.0, now - self._start_time)
                if dwell >= self.min_dwell_seconds:
                    prev_app = self._current_app
                    prev_bundle = self._current_bundle
                    event = EventIn(
                        source="app_focus",
                        event_type="app_focus",
                        timestamp=datetime.now(timezone.utc),
                        domain_or_app=prev_app,
                        title=f"Focused {prev_app}",
                        content_text=f"Switched away from {prev_app} after {round(dwell, 2)}s",
                        raw_payload={
                            "app_name": prev_app,
                            "bundle_id": prev_bundle,
                            "dwell_seconds": round(dwell, 2),
                        },
                        privacy_tier="local_only",
                    )
                    if self.emit_fn:
                        try:
                            self.emit_fn(event)
                            emitted = True
                        except Exception as exc:
                            logger.warning("Error emitting app_focus event: %s", exc)

            # Start new session if switched to an allowed app
            if new_app is not None:
                self._current_app = new_app
                self._current_bundle = new_bundle
                self._start_time = now
            else:
                self._current_app = None
                self._current_bundle = ""
                self._start_time = 0.0

            return emitted

    def flush(self) -> bool:
        """Closes out the active app session and emits final dwell event."""
        with self._lock:
            if self._current_app is None:
                return False

            now = self.now_fn()
            dwell = max(0.0, now - self._start_time)
            emitted = False

            if dwell >= self.min_dwell_seconds:
                prev_app = self._current_app
                prev_bundle = self._current_bundle
                event = EventIn(
                    source="app_focus",
                    event_type="app_focus",
                    timestamp=datetime.now(timezone.utc),
                    domain_or_app=prev_app,
                    title=f"Focused {prev_app}",
                    content_text=f"Switched away from {prev_app} after {round(dwell, 2)}s",
                    raw_payload={
                        "app_name": prev_app,
                        "bundle_id": prev_bundle,
                        "dwell_seconds": round(dwell, 2),
                    },
                    privacy_tier="local_only",
                )
                if self.emit_fn:
                    try:
                        self.emit_fn(event)
                        emitted = True
                    except Exception as exc:
                        logger.warning("Error emitting app_focus flush event: %s", exc)

            self._current_app = None
            self._current_bundle = ""
            self._start_time = 0.0
            return emitted


class ZshHistoryTailer:
    """Incremental byte-offset tailer for ~/.zsh_history with secret scrubbing and crash resilience."""

    def __init__(
        self,
        history_path: Path,
        state_file: Path,
        emit_fn: Callable[[EventIn], None],
    ) -> None:
        self.history_path = Path(history_path).expanduser().resolve()
        self.state_file = Path(state_file).expanduser().resolve()
        self.emit_fn = emit_fn
        self._lock = threading.Lock()

    def _load_state(self) -> dict[str, Any]:
        if self.state_file.is_file():
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception as exc:
                logger.warning("Could not read zsh state file %s: %s", self.state_file, exc)
        return {}

    def _save_state(self, offset: int, inode: int | None, size: int | None) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = self.state_file.with_suffix(
                f".tmp.{os.getpid()}.{secrets.token_hex(4)}"
            )
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump({"offset": offset, "inode": inode, "size": size}, f, indent=2)
            try:
                os.chmod(tmp_file, 0o600)
            except OSError:
                pass
            os.replace(tmp_file, self.state_file)
        except Exception as exc:
            logger.warning("Could not atomically save zsh state to %s: %s", self.state_file, exc)

    def poll_new_commands(self) -> int:
        """Reads newly appended commands incrementally by byte offset.

        Handles extended timestamps, joins multiline backslash continuations, replaces
        invalid non-UTF-8 bytes gracefully, scrubs secrets, and advances offset atomically.
        """
        with self._lock:
            try:
                if not self.history_path.is_file():
                    return 0
                st = self.history_path.stat()
            except OSError:
                return 0

            state = self._load_state()
            saved_offset = int(state.get("offset", 0))
            saved_inode = state.get("inode")

            # Check for file truncation or rotation
            if st.st_size < saved_offset or (saved_inode is not None and st.st_ino != saved_inode):
                saved_offset = 0

            if st.st_size <= saved_offset:
                return 0

            # Read new bytes from history file
            try:
                with open(self.history_path, "rb") as f:
                    f.seek(saved_offset)
                    chunk = f.read(st.st_size - saved_offset)
            except OSError as exc:
                logger.warning("Failed to read zsh history at %s: %s", self.history_path, exc)
                return 0

            if not chunk or b"\n" not in chunk:
                # No complete line available yet; wait for trailing newline
                return 0

            last_nl_pos = chunk.rfind(b"\n")
            complete_chunk = chunk[: last_nl_pos + 1]

            raw_lines = complete_chunk.split(b"\n")
            if raw_lines and raw_lines[-1] == b"":
                raw_lines.pop()

            current_cmd_parts: list[str] = []
            current_cmd_bytes_len = 0
            current_cmd_epoch: int | None = None
            current_cmd_elapsed: int | None = None
            pending_start_offset = saved_offset
            emitted_count = 0

            def _emit_current_command() -> None:
                nonlocal pending_start_offset, current_cmd_bytes_len, current_cmd_parts
                nonlocal current_cmd_epoch, current_cmd_elapsed, emitted_count

                if not current_cmd_parts:
                    return

                full_cmd = "\n".join(current_cmd_parts)
                cmd_epoch = current_cmd_epoch
                current_cmd_parts = []
                current_cmd_epoch = None
                current_cmd_elapsed = None

                if not full_cmd.strip():
                    pending_start_offset += current_cmd_bytes_len
                    current_cmd_bytes_len = 0
                    self._save_state(pending_start_offset, st.st_ino, st.st_size)
                    return

                scrubbed_cmd = scrub_secrets(full_cmd)

                if cmd_epoch is not None:
                    try:
                        timestamp = datetime.fromtimestamp(cmd_epoch, tz=timezone.utc)
                    except (OSError, ValueError, OverflowError):
                        timestamp = datetime.now(timezone.utc)
                else:
                    timestamp = datetime.now(timezone.utc)

                title_line = scrubbed_cmd.splitlines()[0].strip()[:60]
                title = f"zsh: {title_line}"

                event = EventIn(
                    source="terminal",
                    event_type="terminal_command",
                    timestamp=timestamp,
                    domain_or_app="zsh",
                    title=title,
                    content_text=scrubbed_cmd,
                    raw_payload={"command": scrubbed_cmd},
                    privacy_tier="local_only",
                )

                self.emit_fn(event)
                emitted_count += 1

                pending_start_offset += current_cmd_bytes_len
                current_cmd_bytes_len = 0
                self._save_state(pending_start_offset, st.st_ino, st.st_size)

            for raw_line in raw_lines:
                line_byte_len = len(raw_line) + 1  # includes \n
                line_str = raw_line.decode("utf-8", errors="replace").rstrip("\r")

                m = EXTENDED_HISTORY_RE.match(line_str)
                if m:
                    # If a pending command was already accumulating, finalize and emit it first
                    if current_cmd_parts:
                        _emit_current_command()

                    try:
                        current_cmd_epoch = int(m.group(1))
                        current_cmd_elapsed = int(m.group(2))
                    except ValueError:
                        current_cmd_epoch = None
                        current_cmd_elapsed = None
                    cmd_part = m.group(3)
                else:
                    cmd_part = line_str

                current_cmd_bytes_len += line_byte_len

                # Check trailing backslash parity: only an odd number of trailing
                # backslashes indicates line continuation. Even backslashes (e.g. echo foo\\)
                # represent an escaped literal backslash and terminate the command line.
                trailing_slashes = len(cmd_part) - len(cmd_part.rstrip("\\"))
                is_continuation = (trailing_slashes % 2 == 1)

                if is_continuation:
                    current_cmd_parts.append(cmd_part)
                    continue
                else:
                    current_cmd_parts.append(cmd_part)

                # Command is complete
                _emit_current_command()

            return emitted_count
