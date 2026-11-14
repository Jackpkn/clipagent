"""Unit tests for laptop file backfill, file watcher, PDF/CV indexer, and git context collector."""

import io
from pathlib import Path
import subprocess
import threading
import time
import pypdf
import pytest

from pime_brain.collectors import (
    LocalFileCollector,
    collect_git_snapshots,
    is_excluded_local_path,
)
from pime_brain.models import EventIn


def _create_minimal_pdf(text: str) -> bytes:
    """Generates valid minimal single-page PDF containing text for test extraction."""
    # Build clean PDF stream
    text_escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream_content = f"BT /F1 18 Tf 50 700 Td ({text_escaped}) Tj ET\n".encode("utf-8")
    stream_len = len(stream_content)

    body = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(stream_len).encode("ascii") + b" >> stream\n"
        + stream_content
        + b"endstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
    )

    # Compute object byte offsets for xref
    offsets = [0]
    for obj_id in range(1, 6):
        pos = body.find(f"{obj_id} 0 obj".encode("ascii"))
        offsets.append(pos)

    xref = (
        b"xref\n"
        b"0 6\n"
        b"0000000000 65535 f \n"
        + b"".join(f"{offset:010d} 00000 n \n".encode("ascii") for offset in offsets[1:])
        + b"trailer << /Size 6 /Root 1 0 R >>\n"
        b"startxref\n"
        + str(len(body)).encode("ascii")
        + b"\n%%EOF\n"
    )
    return body + xref


def _create_encrypted_pdf(text: str, password: str = "secretpass") -> bytes:
    """Generates encrypted PDF with given password."""
    base_pdf = _create_minimal_pdf(text)
    reader = pypdf.PdfReader(io.BytesIO(base_pdf))
    writer = pypdf.PdfWriter()
    writer.append(reader)
    writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_is_excluded_local_path(tmp_path: Path) -> None:
    """Verifies exclusion rules for sensitive directories, files, keywords, and traversal."""
    root = tmp_path / "allowlisted"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    # 1. Denied directories/components
    assert is_excluded_local_path(root / ".env")
    assert is_excluded_local_path(root / ".env.local")
    assert is_excluded_local_path(root / ".env.production")
    assert is_excluded_local_path(root / ".ssh" / "id_rsa")
    assert is_excluded_local_path(root / ".gnupg" / "secring.gpg")
    assert is_excluded_local_path(root / ".aws" / "credentials")
    assert is_excluded_local_path(root / ".kube" / "config")
    assert is_excluded_local_path(root / ".docker" / "config.json")
    assert is_excluded_local_path(root / ".git" / "config")
    assert is_excluded_local_path(root / ".venv" / "bin" / "python")
    assert is_excluded_local_path(root / "venv" / "lib" / "module.py")
    assert is_excluded_local_path(root / "node_modules" / "pkg" / "index.js")
    assert is_excluded_local_path(root / "__pycache__" / "file.pyc")
    assert is_excluded_local_path(root / ".DS_Store")

    # 2. Private key extensions & filenames
    assert is_excluded_local_path(root / "server.pem")
    assert is_excluded_local_path(root / "privkey.key")
    assert is_excluded_local_path(root / "cert.p12")
    assert is_excluded_local_path(root / "cert.pfx")
    assert is_excluded_local_path(root / "vault.kdbx")
    assert is_excluded_local_path(root / "putty.ppk")
    assert is_excluded_local_path(root / "id_rsa")
    assert is_excluded_local_path(root / "id_ed25519")
    assert is_excluded_local_path(root / "id_ecdsa")
    assert is_excluded_local_path(root / "id_rsa.pub")

    # 3. Sensitive financial/tax/credential keywords
    assert is_excluded_local_path(root / "bank_statement.pdf")
    assert is_excluded_local_path(root / "bankstatement.pdf")
    assert is_excluded_local_path(root / "tax_2024.pdf")
    assert is_excluded_local_path(root / "taxes_return.pdf")
    assert is_excluded_local_path(root / "w2_2023.pdf")
    assert is_excluded_local_path(root / "1099_misc.pdf")
    assert is_excluded_local_path(root / "ssn_card.pdf")
    assert is_excluded_local_path(root / "us_passport.pdf")
    assert is_excluded_local_path(root / "payroll_march.pdf")
    assert is_excluded_local_path(root / "payslip_nov.pdf")
    assert is_excluded_local_path(root / "client_secret.json")
    assert is_excluded_local_path(root / "credentials.json")
    assert is_excluded_local_path(root / "db_password.txt")
    assert is_excluded_local_path(root / "auth_token.txt")

    # 4. Lockfiles & minified assets
    assert is_excluded_local_path(root / "package-lock.json")
    assert is_excluded_local_path(root / "yarn.lock")
    assert is_excluded_local_path(root / "bundle.min.js")

    # 5. Legitimate files MUST NOT be blocked!
    assert not is_excluded_local_path(root / "resume.pdf", [root])
    assert not is_excluded_local_path(root / "cv.pdf", [root])
    assert not is_excluded_local_path(root / "career_notes.md", [root])
    assert not is_excluded_local_path(root / "architecture.md", [root])
    assert not is_excluded_local_path(root / "syntax.py", [root])
    assert not is_excluded_local_path(root / "taxonomy.md", [root])
    assert not is_excluded_local_path(root / "attach.py", [root])
    assert not is_excluded_local_path(root / "tokenizer.py", [root])
    assert not is_excluded_local_path(root / "contact.txt", [root])

    # 6. Symlink traversal guard: symlink pointing outside allowlisted root is blocked!
    outside_file = outside / "sensitive_outside.txt"
    outside_file.write_text("outside secret")
    symlink_file = root / "escape_symlink.txt"
    symlink_file.symlink_to(outside_file)

    assert is_excluded_local_path(symlink_file, [root])

    # Symlink pointing inside root to valid file is allowed
    inside_target = root / "valid_target.txt"
    inside_target.write_text("inside allowed")
    inside_symlink = root / "inside_link.txt"
    inside_symlink.symlink_to(inside_target)
    assert not is_excluded_local_path(inside_symlink, [root])


def test_local_file_collector_backfill_and_dedupe(tmp_path: Path) -> None:
    """Review Focus #4: Scans CV PDF & MD notes, skips .env/bank/corrupt PDFs, dedupes via SHA256."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_file = tmp_path / "collector_state" / "file_hashes.json"

    # 1. Populate valid readable files
    cv_pdf = workspace / "Jane_Doe_CV.pdf"
    cv_pdf.write_bytes(_create_minimal_pdf("Jane Doe Senior Principal Engineer Resume"))

    notes_md = workspace / "career_notes.md"
    notes_md.write_text(
        "# Career Objectives\nFocus on distributed systems.\n"
        "export OPENAI_API_KEY=sk-proj-123456789012345678901234\n"
    )

    code_py = workspace / "pipeline.py"
    code_py.write_text("def run():\n    return 'hello world'\n")

    # 2. Populate files that should be skipped or gracefully handled
    env_file = workspace / ".env"
    env_file.write_text("DATABASE_URL=postgres://user:pass@localhost/db\n")

    bank_pdf = workspace / "bank_statement.pdf"
    bank_pdf.write_bytes(_create_minimal_pdf("Account balance $50,000"))

    corrupt_pdf = workspace / "broken.pdf"
    corrupt_pdf.write_bytes(b"not a valid pdf content")

    encrypted_pdf = workspace / "locked.pdf"
    encrypted_pdf.write_bytes(_create_encrypted_pdf("Secret tax doc", password="mypassword"))

    outside_dir = tmp_path / "outside_leak"
    outside_dir.mkdir()
    outside_target = outside_dir / "target.txt"
    outside_target.write_text("leaked content")
    escape_link = workspace / "symlink_leak.txt"
    escape_link.symlink_to(outside_target)

    emitted_events: list[EventIn] = []

    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted_events.append,
    )

    # First backfill run: scans valid files, skips forbidden & corrupt files cleanly without crashing
    count = collector.run_backfill()
    assert count == 3
    assert len(emitted_events) == 3

    emitted_titles = {e.title for e in emitted_events}
    assert "Jane_Doe_CV.pdf" in emitted_titles
    assert "career_notes.md" in emitted_titles
    assert "pipeline.py" in emitted_titles
    assert ".env" not in emitted_titles
    assert "bank_statement.pdf" not in emitted_titles
    assert "broken.pdf" not in emitted_titles
    assert "locked.pdf" not in emitted_titles
    assert "symlink_leak.txt" not in emitted_titles

    # Verify event fields and privacy tier
    for e in emitted_events:
        assert e.source == "laptop_file"
        assert e.event_type == "file_indexed"
        assert e.domain_or_app == "local_fs"
        assert e.privacy_tier == "local_only"
        assert "sha256" in e.raw_payload
        assert "path" in e.raw_payload

    # Verify secret in career_notes.md was scrubbed
    notes_event = next(e for e in emitted_events if e.title == "career_notes.md")
    assert "sk-proj-" not in notes_event.content_text
    assert "[REDACTED]" in notes_event.content_text
    assert "Focus on distributed systems." in notes_event.content_text

    # Verify CV PDF extracted text
    cv_event = next(e for e in emitted_events if e.title == "Jane_Doe_CV.pdf")
    assert "Jane Doe Senior Principal Engineer" in cv_event.content_text

    # Second backfill run on unchanged files: SHA256 matches cache -> emits 0 events!
    emitted_events.clear()
    count_second = collector.run_backfill()
    assert count_second == 0
    assert len(emitted_events) == 0

    # Modify career_notes.md: third backfill run emits exactly 1 updated event!
    notes_md.write_text("# Career Objectives Updated\nAdded leadership targets.\n")
    count_third = collector.run_backfill()
    assert count_third == 1
    assert len(emitted_events) == 1
    assert emitted_events[0].title == "career_notes.md"
    assert "Added leadership targets." in emitted_events[0].content_text


def test_local_file_collector_process_path(tmp_path: Path) -> None:
    """Verifies single-file processing, size bounds, and containment enforcement."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_file = tmp_path / "state.json"

    emitted: list[EventIn] = []
    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted.append,
        max_file_bytes=1024,
        max_chars=50,
    )

    doc = workspace / "doc.md"
    doc.write_text("Short documentation note.")

    # Process single path
    assert collector.process_path(doc) is True
    assert len(emitted) == 1

    # Re-processing unchanged path returns False
    assert collector.process_path(doc) is False
    assert len(emitted) == 1

    # Processing excluded path returns False
    env_file = workspace / ".env.local"
    env_file.write_text("SECRET=123")
    assert collector.process_path(env_file) is False

    # Processing path outside allowlisted dirs returns False
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("Hello")
    assert collector.process_path(outside_file) is False

    # Oversized file (> max_file_bytes) returns False
    big_file = workspace / "huge.txt"
    big_file.write_text("A" * 2048)
    assert collector.process_path(big_file) is False


def test_local_file_collector_watch_loop(tmp_path: Path) -> None:
    """Verifies watchdog observer catches new/edited files and stops cleanly via stop_event."""
    workspace = tmp_path / "watched_workspace"
    workspace.mkdir()
    state_file = tmp_path / "watch_state.json"

    emitted: list[EventIn] = []
    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted.append,
    )

    stop_event = threading.Event()
    worker = threading.Thread(
        target=collector.watch_loop,
        args=(stop_event,),
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    worker.start()

    try:
        # Give watchdog observer moment to bind
        time.sleep(0.3)

        # Create valid markdown file
        note = workspace / "quick_note.md"
        note.write_text("# Quick Note\nRemember to write tests.\n")

        # Create excluded .env file (must be ignored)
        env = workspace / ".env"
        env.write_text("SECRET_VAL=true\n")

        # Wait for file events to trigger
        time.sleep(0.5)

        # Verify quick_note was captured
        titles = {e.title for e in emitted}
        assert "quick_note.md" in titles
        assert ".env" not in titles

    finally:
        stop_event.set()
        worker.join(timeout=3.0)
        assert not worker.is_alive()


def _run_git(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


def test_collect_git_snapshots(tmp_path: Path) -> None:
    """Verifies git metadata extraction, secret scrubbing, and state deduplication."""
    repo_dir = tmp_path / "sample_repo"
    repo_dir.mkdir()
    state_file = tmp_path / "git_state.json"

    # 1. Initialize git repo
    _run_git(["git", "init", "-b", "main"], cwd=repo_dir)
    _run_git(["git", "config", "user.name", "Test User"], cwd=repo_dir)
    _run_git(["git", "config", "user.email", "test@example.com"], cwd=repo_dir)

    # Initially empty repo (no commits) -> safely skipped!
    emitted: list[EventIn] = []
    count = collect_git_snapshots([repo_dir], state_file, emitted.append)
    assert count == 0
    assert len(emitted) == 0

    # Non-existent or non-git dir -> safely skipped!
    fake_dir = tmp_path / "non_existent"
    count_fake = collect_git_snapshots([fake_dir], state_file, emitted.append)
    assert count_fake == 0

    # 2. Make commits including secret in subject to test scrubber
    (repo_dir / "README.md").write_text("# Sample Repo\n")
    _run_git(["git", "add", "README.md"], cwd=repo_dir)
    _run_git(["git", "commit", "-m", "Initial commit for project"], cwd=repo_dir)

    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "app.py").write_text("print('app')\n")
    _run_git(["git", "add", "src/app.py"], cwd=repo_dir)
    _run_git(
        ["git", "commit", "-m", "feat: add app runner with sk-proj-123456789012345678901234 key"],
        cwd=repo_dir,
    )

    # 3. First snapshot run on clean repo with 2 commits
    count = collect_git_snapshots([repo_dir], state_file, emitted.append)
    assert count == 1
    assert len(emitted) == 1

    ev = emitted[0]
    assert ev.source == "git_activity"
    assert ev.event_type == "git_snapshot"
    assert ev.domain_or_app == "sample_repo"
    assert ev.privacy_tier == "local_only"
    assert ev.raw_payload["branch"] == "main"
    assert len(ev.raw_payload["head_sha"]) == 40
    assert ev.raw_payload["changed_extensions"] == []

    # Verify commit subject scrubbing
    assert "sk-proj-" not in ev.content_text
    assert "[REDACTED]" in ev.content_text
    assert "Initial commit for project" in ev.content_text

    # 4. Second snapshot on unchanged clean repo: emits 0 (deduped!)
    emitted.clear()
    count_second = collect_git_snapshots([repo_dir], state_file, emitted.append)
    assert count_second == 0
    assert len(emitted) == 0

    # 5. Dirty working tree with modified and unstaged files
    (repo_dir / "src" / "app.py").write_text("print('app modified')\n")
    (repo_dir / "index.ts").write_text("console.log('ts')\n")
    (repo_dir / "notes.txt").write_text("just notes\n")

    count_third = collect_git_snapshots([repo_dir], state_file, emitted.append)
    assert count_third == 1
    assert len(emitted) == 1

    ev_dirty = emitted[0]
    # Changed extensions must be sorted unique extensions only, no diff hunks or file content
    assert ev_dirty.raw_payload["changed_extensions"] == [".py", ".ts", ".txt"]

    # 6. Re-running with same dirty working tree emits 0 (deduped against dirty signature!)
    emitted.clear()
    count_fourth = collect_git_snapshots([repo_dir], state_file, emitted.append)
    assert count_fourth == 0
    assert len(emitted) == 0


def test_symlink_inside_allowlist_pointing_to_denied_target_blocked(tmp_path: Path) -> None:
    """Critical #1: Symlinks inside allowlisted root pointing to denied targets (.env, bank pdf, ssh) are blocked."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_file = tmp_path / "state.json"

    # 1. Denied files inside workspace
    env_file = workspace / ".env"
    env_file.write_text("SECRET=1")

    bank_pdf = workspace / "bank_statement.pdf"
    bank_pdf.write_bytes(_create_minimal_pdf("Account balance"))

    ssh_dir = workspace / ".ssh"
    ssh_dir.mkdir()
    key_file = ssh_dir / "id_rsa"
    key_file.write_text("private key")

    # 2. Innocent-looking symlinks pointing to denied targets
    sym_env = workspace / "innocent_env.md"
    sym_env.symlink_to(env_file)

    sym_bank = workspace / "innocent_bank.pdf"
    sym_bank.symlink_to(bank_pdf)

    sym_ssh = workspace / "innocent_ssh.txt"
    sym_ssh.symlink_to(key_file)

    # All symlinks pointing to denied targets must be excluded
    assert is_excluded_local_path(sym_env, [workspace]) is True
    assert is_excluded_local_path(sym_bank, [workspace]) is True
    assert is_excluded_local_path(sym_ssh, [workspace]) is True

    # Backfill must emit 0 events for these
    emitted: list[EventIn] = []
    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted.append,
    )
    count = collector.run_backfill()
    assert count == 0
    assert len(emitted) == 0


def test_symlink_outside_allowlist_pointing_inward_blocked(tmp_path: Path) -> None:
    """Important #2: Symlink outside allowlisted dir pointing inward to valid note is blocked by bidirectional containment."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    state_file = tmp_path / "state.json"

    valid_note = workspace / "valid_note.md"
    valid_note.write_text("# Valid Note\nInside allowlisted dir.")

    outside_link = outside / "outside_link.md"
    outside_link.symlink_to(valid_note)

    # Bidirectional containment: outside symlink pointing inward is excluded
    assert is_excluded_local_path(outside_link, [workspace]) is True
    assert is_excluded_local_path(valid_note, [workspace]) is False

    emitted: list[EventIn] = []
    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted.append,
    )
    assert collector.process_path(outside_link) is False
    assert len(emitted) == 0

    assert collector.process_path(valid_note) is True
    assert len(emitted) == 1


def test_env_suffix_and_infix_variants_blocked(tmp_path: Path) -> None:
    """Important #4: Block .env suffix and infix variants like docker.env, staging.env, docker.env.json, app.env.yaml."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    # Suffix variants
    assert is_excluded_local_path(workspace / "docker.env", [workspace]) is True
    assert is_excluded_local_path(workspace / "staging.env", [workspace]) is True

    # Infix variants
    assert is_excluded_local_path(workspace / "docker.env.json", [workspace]) is True
    assert is_excluded_local_path(workspace / "app.env.yaml", [workspace]) is True
    assert is_excluded_local_path(workspace / "backup.env_old", [workspace]) is True

    # Legitimate non-env file
    assert is_excluded_local_path(workspace / "environment.md", [workspace]) is False


def test_invalid_non_utf8_binary_bytes_skipped(tmp_path: Path) -> None:
    """Important #3: Non-UTF-8 binary bytes inside .txt/.md are cleanly skipped with 0 events and no crash."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_file = tmp_path / "state.json"

    corrupt_txt = workspace / "binary_data.txt"
    corrupt_txt.write_bytes(b"\x80\x81\xff\xfe\x00\x01\xfa\xfb")

    corrupt_md = workspace / "binary_data.md"
    corrupt_md.write_bytes(b"\xc3\x28\xfe\xed")

    valid_md = workspace / "clean_note.md"
    valid_md.write_text("# Clean Note\nThis is valid UTF-8 text.")

    emitted: list[EventIn] = []
    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted.append,
    )

    count = collector.run_backfill()
    assert count == 1
    assert len(emitted) == 1
    assert emitted[0].title == "clean_note.md"


def test_watchdog_file_moved_event(tmp_path: Path) -> None:
    """Minor #5/#7: Watchdog FileMovedEvent on_moved processes destination path cleanly."""
    from watchdog.events import FileMovedEvent
    from pime_brain.collectors.files import _FileEventHandler

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_file = tmp_path / "state.json"

    emitted: list[EventIn] = []
    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=emitted.append,
    )
    handler = _FileEventHandler(collector)

    # Initial file with unsupported extension
    src = workspace / "temp_file.tmp"
    src.write_text("# Moved Note Content")

    # Destination file with supported extension
    dest = workspace / "moved_note.md"
    dest.write_text("# Moved Note Content")

    # Simulate FileMovedEvent dispatch
    event = FileMovedEvent(src_path=str(src), dest_path=str(dest))
    handler.on_moved(event)

    assert len(emitted) == 1
    assert emitted[0].title == "moved_note.md"
    assert "Moved Note Content" in emitted[0].content_text


def test_emit_failure_prevents_cache_update_and_allows_retry(tmp_path: Path) -> None:
    """Minor #7: Exception raised inside emit_fn prevents updating hash_cache.json, allowing subsequent retry."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_file = tmp_path / "state.json"

    should_fail = True
    emitted: list[EventIn] = []

    def unreliable_emit(event: EventIn) -> None:
        if should_fail:
            raise RuntimeError("Temporary network timeout")
        emitted.append(event)

    collector = LocalFileCollector(
        allowlisted_dirs=[workspace],
        state_file=state_file,
        emit_fn=unreliable_emit,
    )

    doc = workspace / "retry_note.md"
    doc.write_text("# Retry Test\nMust not save state on failure.\n")

    # First attempt: emit_fn raises exception -> returns False and cache not updated
    assert collector.process_path(doc) is False
    assert len(emitted) == 0
    assert str(doc.resolve()) not in collector._cache

    # Second attempt: backend recovered, emit succeeds -> returns True and cache saved
    should_fail = False
    assert collector.process_path(doc) is True
    assert len(emitted) == 1
    assert str(doc.resolve()) in collector._cache

