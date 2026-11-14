"""Unit tests for frontmost app monitor, zsh history tailer, and collector daemon."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch
import httpx
import pytest

from pime_brain.collectors import (
    DEFAULT_BLOCKED_APP_NAMES,
    DEFAULT_BLOCKED_BUNDLE_IDS,
    CollectorDaemon,
    FrontmostAppMonitor,
    ZshHistoryTailer,
)
from pime_brain.collectors.apps_and_shell import default_frontmost_app_probe
from pime_brain.collectors.daemon import (
    resolve_collector_auth_token,
    validate_brain_url,
)
from pime_brain.config import BrainConfig
from pime_brain.models import EventIn


# ============================================================================
# FrontmostAppMonitor & default_frontmost_app_probe Tests
# ============================================================================


def test_default_frontmost_app_probe_lsappinfo_parsing():
    """Verify default_frontmost_app_probe queries lsappinfo safely without Accessibility."""
    with patch("subprocess.run") as mock_run:
        # 1. Successful lsappinfo front and info query
        mock_front = MagicMock()
        mock_front.returncode = 0
        mock_front.stdout = 'ASN:0x0-0x12345: "Visual Studio Code"\n'

        mock_info = MagicMock()
        mock_info.returncode = 0
        mock_info.stdout = '"CFBundleIdentifier"="com.microsoft.VSCode"\n'

        mock_run.side_effect = [mock_front, mock_info]

        result = default_frontmost_app_probe()
        assert result == ("Visual Studio Code", "com.microsoft.VSCode")

        # Verify safe subprocess arguments (no shell=True, safe timeout)
        assert mock_run.call_count == 2
        first_call = mock_run.call_args_list[0]
        assert first_call[0][0] == ["lsappinfo", "front"]
        assert first_call[1].get("shell") is not True


def test_default_frontmost_app_probe_null_or_error_returns_none():
    """Verify probe returns None when lsappinfo returns NULL or encounters errors."""
    with patch("subprocess.run") as mock_run:
        mock_front = MagicMock()
        mock_front.returncode = 0
        mock_front.stdout = "[ NULL ]\n"
        mock_run.return_value = mock_front

        assert default_frontmost_app_probe() is None

    with patch("subprocess.run", side_effect=FileNotFoundError("No lsappinfo")):
        assert default_frontmost_app_probe() is None

    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["lsappinfo"], timeout=2.0)):
        assert default_frontmost_app_probe() is None


def test_frontmost_app_monitor_drops_blocked_apps():
    """Verify monitor blocks 1Password, Bitwarden, Keychain Access, Passwords silently."""
    emitted: list[EventIn] = []
    fake_time = 1000.0

    probe_results = [
        ("1Password", "com.agilebits.onepassword7"),
        ("1Password 7", "com.agilebits.onepassword7"),
        ("Bitwarden", "com.bitwarden.desktop"),
        ("Keychain Access", "com.apple.keychainaccess"),
        ("Passwords", "com.apple.Passwords"),
        ("passwords", "com.apple.passwords"),
        ("My 1password Vault", "com.custom.vault"),
    ]
    probe_idx = 0

    def mock_probe():
        nonlocal probe_idx
        if probe_idx < len(probe_results):
            res = probe_results[probe_idx]
            probe_idx += 1
            return res
        return None

    monitor = FrontmostAppMonitor(
        probe_fn=mock_probe,
        blocked_apps=DEFAULT_BLOCKED_APP_NAMES,
        blocked_bundle_ids=DEFAULT_BLOCKED_BUNDLE_IDS,
        emit_fn=emitted.append,
        now_fn=lambda: fake_time,
    )

    for _ in range(len(probe_results)):
        fake_time += 10.0
        monitor.poll()

    monitor.flush()
    # Absolutely zero events should be emitted for any blocked apps
    assert len(emitted) == 0


def test_frontmost_app_monitor_dwell_transition_and_blocked_switching():
    """Verify monitor emits coarse dwell transitions on app switch and cleans up when switching to blocked app."""
    emitted: list[EventIn] = []
    fake_time = 1000.0

    current_app_state: tuple[str, str] | None = ("Visual Studio Code", "com.microsoft.VSCode")

    monitor = FrontmostAppMonitor(
        probe_fn=lambda: current_app_state,
        blocked_apps=DEFAULT_BLOCKED_APP_NAMES,
        blocked_bundle_ids=DEFAULT_BLOCKED_BUNDLE_IDS,
        emit_fn=emitted.append,
        now_fn=lambda: fake_time,
        min_dwell_seconds=1.0,
    )

    # 1. Start session in VS Code (dwell = 0)
    monitor.poll()
    assert len(emitted) == 0

    # 2. Dwell in VS Code for 12.5 seconds
    fake_time += 12.5
    monitor.poll()  # Same app, no switch yet
    assert len(emitted) == 0

    # 3. Switch to Terminal
    fake_time += 1.0  # total 13.5s in VS Code
    current_app_state = ("Terminal", "com.apple.Terminal")
    monitor.poll()

    assert len(emitted) == 1
    ev1 = emitted[0]
    assert ev1.source == "app_focus"
    assert ev1.event_type == "app_focus"
    assert ev1.domain_or_app == "Visual Studio Code"
    assert "Visual Studio Code" in ev1.title
    assert ev1.privacy_tier == "local_only"
    assert ev1.raw_payload["app_name"] == "Visual Studio Code"
    assert ev1.raw_payload["bundle_id"] == "com.microsoft.VSCode"
    assert ev1.raw_payload["dwell_seconds"] == 13.5

    # 4. Dwell in Terminal for 5.0 seconds
    fake_time += 5.0

    # 5. Switch INTO blocked app: 1Password!
    current_app_state = ("1Password", "com.agilebits.onepassword7")
    monitor.poll()

    # Terminal dwell should be closed and emitted cleanly!
    assert len(emitted) == 2
    ev2 = emitted[1]
    assert ev2.domain_or_app == "Terminal"
    assert ev2.raw_payload["app_name"] == "Terminal"
    assert ev2.raw_payload["dwell_seconds"] == 5.0

    # 6. Dwell in 1Password for 30 seconds
    fake_time += 30.0
    monitor.poll()
    assert len(emitted) == 2  # No event for 1Password

    # 7. Switch to Safari
    current_app_state = ("Safari", "com.apple.Safari")
    monitor.poll()
    assert len(emitted) == 2  # Still 2 events (1Password was never tracked)

    # 8. Flush after 20s in Safari
    fake_time += 20.0
    monitor.flush()
    assert len(emitted) == 3
    ev3 = emitted[2]
    assert ev3.domain_or_app == "Safari"
    assert ev3.raw_payload["dwell_seconds"] == 20.0


def test_frontmost_app_monitor_min_dwell_filter():
    """Verify bounces shorter than min_dwell_seconds are ignored."""
    emitted: list[EventIn] = []
    fake_time = 1000.0
    current_app: tuple[str, str] = ("AppA", "com.appa")

    monitor = FrontmostAppMonitor(
        probe_fn=lambda: current_app,
        emit_fn=emitted.append,
        now_fn=lambda: fake_time,
        min_dwell_seconds=5.0,
    )

    monitor.poll()  # Start AppA
    fake_time += 2.0  # Only 2 seconds (< 5.0s min)
    current_app = ("AppB", "com.appb")
    monitor.poll()  # Switch to AppB

    # AppA should be dropped because 2.0s < 5.0s min dwell
    assert len(emitted) == 0

    fake_time += 10.0  # 10s in AppB (>= 5.0s)
    monitor.flush()
    assert len(emitted) == 1
    assert emitted[0].raw_payload["app_name"] == "AppB"
    assert emitted[0].raw_payload["dwell_seconds"] == 10.0


# ============================================================================
# ZshHistoryTailer Tests (Review Focus #5)
# ============================================================================


def test_zsh_history_extended_timestamps_and_simple_commands(tmp_path: Path):
    """Verify Review Focus #5: extended timestamps, UTC ISO extraction, and metadata."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    # Write extended history commands
    history_file.write_text(
        ": 1731500000:0;git status\n"
        ": 1731500060:5;pytest tests/ -v\n",
        encoding="utf-8",
    )

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = tailer.poll_new_commands()
    assert count == 2
    assert len(emitted) == 2

    ev1, ev2 = emitted[0], emitted[1]

    # Verify ev1
    assert ev1.source == "terminal"
    assert ev1.event_type == "terminal_command"
    assert ev1.domain_or_app == "zsh"
    assert ev1.privacy_tier == "local_only"
    assert ev1.content_text == "git status"
    assert ev1.raw_payload.get("command") == "git status"
    # 1731500000 is 2024-11-13 12:13:20 UTC
    assert ev1.timestamp.year >= 2024
    assert ev1.timestamp.tzinfo is not None

    # Verify ev2
    assert ev2.content_text == "pytest tests/ -v"
    assert ev2.raw_payload.get("command") == "pytest tests/ -v"
    assert ev2.timestamp > ev1.timestamp


def test_zsh_history_multiline_escaped_commands(tmp_path: Path):
    """Verify Review Focus #5: joins multiline backslash-escaped commands cleanly."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    multiline_cmd = (
        ": 1731500100:0;docker run \\\n"
        "  -d \\\n"
        "  --name test-container \\\n"
        "  -p 8080:80 \\\n"
        "  nginx:alpine\n"
        ": 1731500120:0;docker ps\n"
    )
    history_file.write_text(multiline_cmd, encoding="utf-8")

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = tailer.poll_new_commands()
    assert count == 2
    assert len(emitted) == 2

    docker_ev = emitted[0]
    assert "docker run" in docker_ev.content_text
    assert "nginx:alpine" in docker_ev.content_text
    assert "docker ps" == emitted[1].content_text


def test_zsh_history_non_utf8_bytes_resilience(tmp_path: Path):
    """Verify Review Focus #5: invalid non-UTF-8 bytes do not crash tailer or corrupt offset."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    # Corrupted binary bytes embedded in zsh command
    raw_bytes = (
        b": 1731500200:0;echo hello \xff\xfe corrupted\n"
        b": 1731500210:0;git branch -a\n"
    )
    history_file.write_bytes(raw_bytes)

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = tailer.poll_new_commands()
    assert count == 2
    assert len(emitted) == 2
    # Check that error replacement occurred gracefully
    assert "\ufffd" in emitted[0].content_text or "hello" in emitted[0].content_text
    assert emitted[1].content_text == "git branch -a"


def test_zsh_history_secret_masking(tmp_path: Path):
    """Verify Review Focus #5: masks export OPENAI_API_KEY=..., FOO_TOKEN=..., and Bearer headers."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    history_content = (
        ": 1731500300:0;export OPENAI_API_KEY=sk-proj-secret12345678901234567890\n"
        ": 1731500310:0;FOO_TOKEN=ghp_secrettoken1234567890abcdef123456 ./deploy.sh\n"
        ': 1731500320:0;curl -H "Authorization: Bearer secret_bearer_token_12345678" https://api.internal.net\n'
        ': 1731500330:0;echo "start"; export ANTHROPIC_API_KEY=sk-ant-api03-abcdef123456789012345678; echo "done"\n'
    )
    history_file.write_text(history_content, encoding="utf-8")

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    tailer.poll_new_commands()
    assert len(emitted) == 4

    for ev in emitted:
        text = ev.content_text
        raw_cmd = ev.raw_payload.get("command", "")
        title = ev.title
        # No raw secret tokens in any field!
        assert "sk-proj-" not in text
        assert "sk-proj-" not in raw_cmd
        assert "sk-proj-" not in title

        assert "ghp_secrettoken" not in text
        assert "secret_bearer_token" not in text
        assert "sk-ant-api03" not in text

        # Verify [REDACTED] is present
        assert "[REDACTED]" in text or "[REDACTED" in text


def test_zsh_history_incremental_offset_and_truncation_reset(tmp_path: Path):
    """Verify incremental byte offset saves atomically and resets on file truncation/rotation."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    history_file.write_text(
        ": 1731500400:0;cmd_one\n"
        ": 1731500405:0;cmd_two\n",
        encoding="utf-8",
    )

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    # 1. First poll reads both
    count1 = tailer.poll_new_commands()
    assert count1 == 2
    assert state_file.is_file()

    # 2. Second poll without change returns 0
    count2 = tailer.poll_new_commands()
    assert count2 == 0
    assert len(emitted) == 2

    # 3. Append a new command
    with open(history_file, "a", encoding="utf-8") as f:
        f.write(": 1731500410:0;cmd_three\n")

    count3 = tailer.poll_new_commands()
    assert count3 == 1
    assert len(emitted) == 3
    assert emitted[-1].content_text == "cmd_three"

    # 4. Truncate file (file size becomes smaller than saved offset)
    history_file.write_text(": 1731500500:0;truncated_fresh_cmd\n", encoding="utf-8")
    count4 = tailer.poll_new_commands()
    assert count4 == 1
    assert len(emitted) == 4
    assert emitted[-1].content_text == "truncated_fresh_cmd"


def test_zsh_history_partial_eof_line_waits_for_next_poll(tmp_path: Path):
    """Verify partial line without trailing newline at EOF is not consumed until finished."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    # Write completed cmd1 and partial cmd2
    with open(history_file, "wb") as f:
        f.write(b": 1731500600:0;complete_cmd\n")
        f.write(b": 1731500610:0;partial_incomp")  # No newline!

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    # Only complete_cmd should be emitted
    count1 = tailer.poll_new_commands()
    assert count1 == 1
    assert len(emitted) == 1
    assert emitted[0].content_text == "complete_cmd"

    # Now finish the line
    with open(history_file, "ab") as f:
        f.write(b"lete_cmd\n")

    count2 = tailer.poll_new_commands()
    assert count2 == 1
    assert len(emitted) == 2
    assert emitted[1].content_text == "partial_incomplete_cmd"


def test_zsh_history_emit_failure_preserves_offset_for_retry(tmp_path: Path):
    """Verify that if emit_fn raises an exception, the offset is not advanced past failed command."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    history_file.write_text(
        ": 1731500700:0;cmd_ok\n"
        ": 1731500710:0;cmd_fail\n",
        encoding="utf-8",
    )

    fail_on_second = True

    def flaky_emit(event: EventIn):
        if fail_on_second and event.content_text == "cmd_fail":
            raise RuntimeError("Backend temporarily down")
        emitted.append(event)

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=flaky_emit,
    )

    # Poll fails on second command
    with pytest.raises(RuntimeError, match="Backend temporarily down"):
        tailer.poll_new_commands()

    # Only cmd_ok was emitted
    assert len(emitted) == 1
    assert emitted[0].content_text == "cmd_ok"

    # On next poll with healthy emit_fn, cmd_fail is retried and emitted!
    fail_on_second = False
    count2 = tailer.poll_new_commands()
    assert count2 == 1
    assert len(emitted) == 2
    assert emitted[1].content_text == "cmd_fail"


def test_zsh_history_skips_empty_and_whitespace_lines(tmp_path: Path):
    """Verify empty lines and whitespace commands are cleanly skipped."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    history_file.write_text(
        "\n"
        "   \n"
        ": 1731500800:0;   \n"
        ": 1731500810:0;\n"
        ": 1731500820:0;valid_command\n",
        encoding="utf-8",
    )

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = tailer.poll_new_commands()
    assert count == 1
    assert len(emitted) == 1
    assert emitted[0].content_text == "valid_command"


# ============================================================================
# CollectorDaemon & resolve_collector_auth_token Tests
# ============================================================================


def test_resolve_collector_auth_token_discovery(tmp_path: Path):
    """Verify token resolution order: config -> auth_token file -> brain.token file."""
    # 1. Explicit in config
    cfg1 = BrainConfig(pime_dir=tmp_path / "d1", auth_token="explicit_token")
    assert resolve_collector_auth_token(cfg1) == "explicit_token"

    # 2. In auth_token file
    d2 = tmp_path / "d2"
    d2.mkdir(parents=True)
    (d2 / "auth_token").write_text("file_token_0600\n", encoding="utf-8")
    cfg2 = BrainConfig(pime_dir=d2, auth_token="")
    assert resolve_collector_auth_token(cfg2) == "file_token_0600"

    # 3. Fallback to brain.token
    d3 = tmp_path / "d3"
    d3.mkdir(parents=True)
    (d3 / "brain.token").write_text("brain_token_fallback\n", encoding="utf-8")
    cfg3 = BrainConfig(pime_dir=d3, auth_token="")
    assert resolve_collector_auth_token(cfg3) == "brain_token_fallback"

    # 4. None found
    d4 = tmp_path / "d4"
    d4.mkdir(parents=True)
    cfg4 = BrainConfig(pime_dir=d4, auth_token="")
    with pytest.raises(ValueError, match="No auth token found"):
        resolve_collector_auth_token(cfg4)


def test_validate_brain_url():
    """Verify brain_url loopback and local host validation."""
    assert validate_brain_url("http://127.0.0.1:8420") == "http://127.0.0.1:8420"
    assert validate_brain_url("http://localhost:8420") == "http://localhost:8420"
    assert validate_brain_url("http://[::1]:8420") == "http://[::1]:8420"

    # Allowed configured host
    assert validate_brain_url("http://my-host:8420", allowed_host="my-host") == "http://my-host:8420"

    # Disallowed external host
    with pytest.raises(ValueError, match="not a permitted loopback"):
        validate_brain_url("https://malicious.cloud/v1/events")


def test_collector_daemon_enqueue_scrubs_and_spools_atomically(tmp_path: Path):
    """Verify enqueue scrubs secrets BEFORE spooling to pending_events.json."""
    state_dir = tmp_path / "state"
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")

    daemon = CollectorDaemon(
        config=cfg,
        state_dir=state_dir,
    )

    ev = EventIn(
        source="terminal",
        event_type="terminal_command",
        domain_or_app="zsh",
        title="curl with secret",
        content_text="export AWS_SECRET_ACCESS_KEY=sk-proj-supersecret123456789012345",
        raw_payload={"secret": "ghp_abcdefghijklmnopqrstuvwxyz123456"},
    )

    daemon.enqueue(ev)

    spool_file = state_dir / "pending_events.json"
    assert spool_file.is_file()

    with open(spool_file, "r", encoding="utf-8") as f:
        spooled = json.load(f)

    assert len(spooled) == 1
    spooled_item = spooled[0]
    # Secrets must be scrubbed in spool file!
    assert "sk-proj-" not in spooled_item["content_text"]
    assert "ghp_" not in str(spooled_item["raw_payload"])
    assert "[REDACTED]" in spooled_item["content_text"]


def test_collector_daemon_flush_pending_offline_and_recovery(tmp_path: Path):
    """Verify daemon retains pending events when Brain is offline and flushes on recovery."""
    state_dir = tmp_path / "state"
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")

    backend_online = False
    received_requests: list[dict[str, Any]] = []

    def mock_post_fn(url: str, headers: dict[str, str], json_body: dict[str, Any]):
        nonlocal backend_online
        if not backend_online:
            raise httpx.ConnectError("Connection refused: 127.0.0.1:8420")
        received_requests.append({"url": url, "headers": headers, "body": json_body})
        return MagicMock(status_code=202, is_success=True)

    daemon = CollectorDaemon(
        config=cfg,
        state_dir=state_dir,
        post_fn=mock_post_fn,
    )

    # 1. Enqueue two events
    daemon.enqueue(
        EventIn(
            source="terminal",
            event_type="terminal_command",
            content_text="cmd1",
        )
    )
    daemon.enqueue(
        EventIn(
            source="terminal",
            event_type="terminal_command",
            content_text="cmd2",
        )
    )

    # 2. Flush while offline
    flushed = daemon.flush_pending()
    assert flushed == 0

    # Spool must still hold both events!
    spool_file = state_dir / "pending_events.json"
    with open(spool_file, "r", encoding="utf-8") as f:
        spooled = json.load(f)
    assert len(spooled) == 2

    # 3. Backend comes online!
    backend_online = True
    flushed = daemon.flush_pending()
    assert flushed == 2

    # Spool must now be empty
    with open(spool_file, "r", encoding="utf-8") as f:
        spooled = json.load(f)
    assert len(spooled) == 0

    # Verify posted payload
    assert len(received_requests) == 1
    req = received_requests[0]
    assert req["url"] == f"http://{cfg.api_host}:{cfg.api_port}/v1/events"
    assert req["headers"]["Authorization"] == "Bearer test_token"
    assert len(req["body"]["events"]) == 2


def test_collector_daemon_run_once(tmp_path: Path):
    """Verify run_once coordinates folder backfill, git, zsh history, app monitor, and flush."""
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")
    state_dir = tmp_path / "state"

    # Setup mock watch dir with 1 file
    watch_dir = tmp_path / "watched"
    watch_dir.mkdir()
    (watch_dir / "doc.txt").write_text("Hello collector", encoding="utf-8")

    # Setup mock zsh history
    history_file = tmp_path / ".zsh_history"
    history_file.write_text(": 1731500900:0;echo 'ready'\n", encoding="utf-8")

    flushed_batches: list[dict[str, Any]] = []

    def mock_post_fn(url: str, headers: dict[str, str], json_body: dict[str, Any]):
        flushed_batches.append(json_body)
        return MagicMock(status_code=202, is_success=True)

    # Mock probe returning allowed app
    probe_calls = 0

    def mock_probe():
        nonlocal probe_calls
        probe_calls += 1
        return ("Terminal", "com.apple.Terminal")

    daemon = CollectorDaemon(
        config=cfg,
        watch_dirs=[watch_dir],
        history_path=history_file,
        probe_fn=mock_probe,
        state_dir=state_dir,
        post_fn=mock_post_fn,
    )

    stats = daemon.run_once()
    assert isinstance(stats, dict)
    assert stats["files"] >= 1
    assert stats["zsh"] >= 1
    assert stats["flushed"] >= 1


# ============================================================================
# CLI pime-brain collect Subcommand Tests
# ============================================================================


def test_cli_collect_subcommand_parser_and_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify CLI parser accepts collect flags and runs successfully."""
    from pime_brain.cli import build_parser, main

    pime_dir = tmp_path / "pime"
    monkeypatch.setenv("PIME_DIR", str(pime_dir))

    parser = build_parser()
    args = parser.parse_args([
        "collect",
        "--watch-dir",
        str(tmp_path / "dir1"),
        "--watch-dir",
        str(tmp_path / "dir2"),
        "--repo",
        str(tmp_path / "repo1"),
        "--history-path",
        str(tmp_path / ".zsh_history"),
        "--interval",
        "5.0",
        "--once",
    ])

    assert args.subcommand == "collect"
    assert len(args.watch_dir) == 2
    assert len(args.repo) == 1
    assert args.history_path == Path(tmp_path / ".zsh_history")
    assert args.interval == 5.0
    assert args.once is True

    # Test main invocation with --once
    with patch("pime_brain.collectors.daemon.CollectorDaemon.run_once") as mock_run_once:
        mock_run_once.return_value = {"files": 0, "git": 0, "zsh": 0, "app": 0, "flushed": 0}
        exit_code = main(["collect", "--once"])
        assert exit_code == 0
        assert mock_run_once.call_count == 1


# ============================================================================
# Review Regression Tests (Critical #1, Important #2, #3, #4, #5)
# ============================================================================


def test_scrubber_env_secret_variations():
    """Verify Critical #1: redacts unquoted .env values with spaces, URL query params, and inline shell assignments."""
    from pime_brain.scrubber import scrub_secrets

    # 1. Unquoted value with spaces
    assert scrub_secrets("MY_SECRET=hello world") == "MY_SECRET=[REDACTED]"

    # 2. Leading indent preserved cleanly
    assert scrub_secrets("  OPENAI_API_KEY=abc") == "  OPENAI_API_KEY=[REDACTED]"

    # 3. Semicolon-chained assignment
    assert scrub_secrets("export OPENAI_API_KEY=abc; ls") == "export OPENAI_API_KEY=[REDACTED]; ls"

    # 4. Quoted value with spaces and shell operator
    assert scrub_secrets('TOKEN="val with spaces" && echo ok') == 'TOKEN=[REDACTED] && echo ok'

    # 5. URL with ampersands in query parameters (does not break on & within URL)
    assert scrub_secrets("DATABASE_URL=postgres://host/db?a=1&secret=2") == "DATABASE_URL=[REDACTED]"

    # 6. Non-API-key multi-word secret
    assert scrub_secrets("export DB_PASS=my secret pass") == "export DB_PASS=[REDACTED]"

    # 7. Background & operator
    assert scrub_secrets("export MY_SECRET=abc & echo ok") == "export MY_SECRET=[REDACTED] & echo ok"
    assert scrub_secrets("MY_TOKEN=abc123 & echo ok") == "MY_TOKEN=[REDACTED] & echo ok"


def test_zsh_history_even_vs_odd_backslash_continuation(tmp_path: Path):
    """Verify Important #3: odd trailing backslashes continue line, even backslashes terminate command."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    # 1. Odd backslash (1) -> line continuation
    # 2. Even backslash (2) -> literal escaped backslash, command terminates
    content = (
        ": 1731500000:0;echo foo\\\n"
        "bar\n"
        ": 1731500001:0;echo foo\\\\\n"
        ": 1731500002:0;ls\n"
    )
    history_file.write_text(content, encoding="utf-8")

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = tailer.poll_new_commands()
    assert count == 3
    assert len(emitted) == 3

    # Command 1 merged multiline: echo foo\ \n bar
    assert "echo foo\\" in emitted[0].content_text
    assert "bar" in emitted[0].content_text

    # Command 2 terminated on line 3: echo foo\\
    assert emitted[1].content_text == "echo foo\\\\"

    # Command 3 parsed as independent command: ls
    assert emitted[2].content_text == "ls"


def test_zsh_history_incomplete_multiline_at_eof_waits(tmp_path: Path):
    """Verify Important #3: incomplete multiline continuation at EOF does not advance offset until finished."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    # Write completed cmd1 and incomplete multiline continuation cmd2
    history_file.write_text(
        ": 1731500010:0;cmd_complete\n"
        ": 1731500020:0;cmd_multiline_part1\\\n",
        encoding="utf-8",
    )

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    # Only cmd_complete should be emitted
    count1 = tailer.poll_new_commands()
    assert count1 == 1
    assert len(emitted) == 1
    assert emitted[0].content_text == "cmd_complete"

    # Append the continuation line
    with open(history_file, "a", encoding="utf-8") as f:
        f.write("cmd_multiline_part2\n")

    count2 = tailer.poll_new_commands()
    assert count2 == 1
    assert len(emitted) == 2
    assert "cmd_multiline_part1\\" in emitted[1].content_text
    assert "cmd_multiline_part2" in emitted[1].content_text


def test_collector_daemon_concurrent_enqueue_during_flush(tmp_path: Path):
    """Verify Important #2: events enqueued concurrently during slow flush are preserved."""
    state_dir = tmp_path / "state"
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")

    flush_started = threading.Event()
    allow_flush_to_finish = threading.Event()

    def slow_post_fn(url: str, headers: dict[str, str], json_body: dict[str, Any]):
        flush_started.set()
        allow_flush_to_finish.wait(timeout=2.0)
        return MagicMock(status_code=202, is_success=True)

    daemon = CollectorDaemon(
        config=cfg,
        state_dir=state_dir,
        post_fn=slow_post_fn,
    )

    # 1. Enqueue initial batch of 2 events
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="initial_1"))
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="initial_2"))

    # 2. Launch flush_pending on background thread
    flush_thread = threading.Thread(target=daemon.flush_pending)
    flush_thread.start()

    # Wait until flush has started (lock released during POST)
    assert flush_started.wait(timeout=1.0)

    # 3. Enqueue 2 new events while flush is in flight!
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="concurrent_3"))
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="concurrent_4"))

    # 4. Allow flush to complete
    allow_flush_to_finish.set()
    flush_thread.join(timeout=2.0)

    # 5. Spool should now contain EXACTLY the 2 concurrently enqueued events!
    spool_file = state_dir / "pending_events.json"
    with open(spool_file, "r", encoding="utf-8") as f:
        remaining = json.load(f)

    assert len(remaining) == 2
    assert remaining[0]["content_text"] == "concurrent_3"
    assert remaining[1]["content_text"] == "concurrent_4"


def test_collector_daemon_client_lifecycle_and_close(tmp_path: Path):
    """Verify Important #4: daemon closes owned client on .close() but does not close caller-injected client."""
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")

    # 1. Daemon-owned client
    daemon_owned = CollectorDaemon(config=cfg, state_dir=tmp_path / "s1")
    client = daemon_owned._get_client()
    assert client is not None
    assert not client.is_closed
    daemon_owned.close()
    assert client.is_closed
    assert daemon_owned.http_client is None

    # 2. Injected client
    mock_injected = MagicMock(spec=httpx.Client)
    daemon_injected = CollectorDaemon(config=cfg, state_dir=tmp_path / "s2", http_client=mock_injected)
    daemon_injected.close()
    # Injected client must NOT be closed!
    assert mock_injected.close.call_count == 0


def test_collector_daemon_spool_file_permissions(tmp_path: Path):
    """Verify Important #2 & #4: state files have 0o600 permissions."""
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")
    state_dir = tmp_path / "s3"
    daemon = CollectorDaemon(config=cfg, state_dir=state_dir)
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="perm_test"))

    spool_file = state_dir / "pending_events.json"
    assert spool_file.is_file()
    mode = spool_file.stat().st_mode & 0o777
    assert mode == 0o600


def test_cli_collect_signal_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify Important #5: CLI handles signals and KeyboardInterrupt cleanly."""
    from pime_brain.cli import main

    monkeypatch.setenv("PIME_DIR", str(tmp_path / "pime"))

    with patch("pime_brain.collectors.daemon.CollectorDaemon.run_forever", side_effect=KeyboardInterrupt):
        exit_code = main(["collect", "--interval", "1.0"])
        assert exit_code == 0


def test_zsh_history_extended_header_interrupts_pending_multiline(tmp_path: Path):
    """Verify Important #3: extended history header on a line emits prior pending multiline cleanly."""
    history_file = tmp_path / ".zsh_history"
    state_file = tmp_path / "zsh_state.json"
    emitted: list[EventIn] = []

    content = (
        ": 1731500000:0;echo a \\\n"
        ": 1731500010:0;git status\n"
    )
    history_file.write_text(content, encoding="utf-8")

    tailer = ZshHistoryTailer(
        history_path=history_file,
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = tailer.poll_new_commands()
    assert count == 2
    assert len(emitted) == 2

    # Command 1 was finalized when line 2 was encountered
    assert emitted[0].content_text == "echo a \\"
    assert emitted[0].timestamp.year >= 2024

    # Command 2 was parsed independently
    assert emitted[1].content_text == "git status"
    assert emitted[1].timestamp > emitted[0].timestamp


def test_collector_daemon_eviction_race_during_flush(tmp_path: Path):
    """Verify Critical #2: suffix matching prevents slicing off unacked items when enqueue evicts during flush."""
    state_dir = tmp_path / "state"
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")

    flush_started = threading.Event()
    allow_flush_to_finish = threading.Event()

    def slow_post_fn(url: str, headers: dict[str, str], json_body: dict[str, Any]):
        flush_started.set()
        allow_flush_to_finish.wait(timeout=2.0)
        return MagicMock(status_code=202, is_success=True)

    daemon = CollectorDaemon(
        config=cfg,
        state_dir=state_dir,
        post_fn=slow_post_fn,
        max_pending=4,  # Small bound to force eviction
    )

    # 1. Enqueue initial batch of 3 events: e1, e2, e3
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="e1"))
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="e2"))
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="e3"))

    # 2. Launch flush on thread
    flush_thread = threading.Thread(target=daemon.flush_pending)
    flush_thread.start()

    assert flush_started.wait(timeout=1.0)

    # 3. During flush, enqueue 3 new events: e4, e5, e6
    # Total enqueued becomes 6 > 4, so e1 and e2 are evicted!
    # Spool on disk before flush completion becomes: [e3, e4, e5, e6]
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="e4"))
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="e5"))
    daemon.enqueue(EventIn(source="terminal", event_type="terminal_command", content_text="e6"))

    # 4. Finish flush
    allow_flush_to_finish.set()
    flush_thread.join(timeout=2.0)

    # 5. Suffix matching must match e3 and preserve e4, e5, e6!
    spool_file = state_dir / "pending_events.json"
    with open(spool_file, "r", encoding="utf-8") as f:
        remaining = json.load(f)

    assert len(remaining) == 3
    assert [item["content_text"] for item in remaining] == ["e4", "e5", "e6"]


def test_collector_daemon_run_forever_sets_stop_event_on_exception(tmp_path: Path):
    """Verify Important #4: run_forever sets stop_event in finally block on exception."""
    cfg = BrainConfig(pime_dir=tmp_path / "pime", auth_token="test_token")
    daemon = CollectorDaemon(config=cfg, state_dir=tmp_path / "s4")

    stop_event = threading.Event()

    with patch.object(daemon, "run_once", side_effect=RuntimeError("Forced failure")):
        with pytest.raises(RuntimeError, match="Forced failure"):
            daemon.run_forever(stop_event=stop_event)

    # stop_event MUST be set so any background watch thread is not hung!
    assert stop_event.is_set()


