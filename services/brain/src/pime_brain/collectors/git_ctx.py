"""Git repository observer and context collector."""

from collections.abc import Callable
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import secrets
import subprocess
from typing import Any

from pime_brain.models import EventIn
from pime_brain.scrubber import scrub_secrets

logger = logging.getLogger(__name__)


def collect_git_snapshots(
    repo_dirs: list[Path],
    state_file: Path,
    emit_fn: Callable[[EventIn], None],
) -> int:
    """Collects git context snapshots for provided repositories with deduplication and secret scrubbing."""
    state_path = Path(state_file).expanduser().resolve()
    state: dict[str, Any] = {}
    if state_path.is_file():
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    state = loaded
        except Exception as e:
            logger.warning("Could not read git state file %s: %s", state_path, e)

    count = 0
    state_modified = False

    for repo in repo_dirs:
        repo_path = Path(repo).expanduser().resolve()
        if not repo_path.is_dir():
            continue

        # 1. Verify repository is valid git work tree
        try:
            res_inside = subprocess.run(
                ["git", "-C", str(repo_path), "rev-parse", "--is-inside-work-tree"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res_inside.returncode != 0 or res_inside.stdout.strip() != "true":
                continue

            # 2. Verify repository has at least one commit
            res_head = subprocess.run(
                ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res_head.returncode != 0:
                continue
            head_sha = res_head.stdout.strip()

            # 3. Read current branch name
            res_branch = subprocess.run(
                ["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            branch = res_branch.stdout.strip() if res_branch.returncode == 0 else "HEAD"

            # 4. Read up to 5 latest commit subjects
            res_log = subprocess.run(
                ["git", "-C", str(repo_path), "log", "-n", "5", "--pretty=format:%s"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            commits = (
                [s.strip() for s in res_log.stdout.splitlines() if s.strip()]
                if res_log.returncode == 0
                else []
            )

            # 5. Extract changed file extensions from working tree
            res_status = subprocess.run(
                ["git", "-C", str(repo_path), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            changed_exts_set: set[str] = set()
            if res_status.returncode == 0 and res_status.stdout:
                for line in res_status.stdout.splitlines():
                    if len(line) < 4:
                        continue
                    # Porcelain format: 2 status chars in cols 0-1, space delimiter in col 2, path in col 3+
                    entry_path = line[3:].strip()
                    if " -> " in entry_path:
                        entry_path = entry_path.split(" -> ")[-1].strip()
                    entry_path = entry_path.strip('"').strip("'")
                    ext = Path(entry_path).suffix.lower()
                    if ext:
                        changed_exts_set.add(ext)

            changed_extensions = sorted(list(changed_exts_set))
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("Git subprocess inspection failed for %s: %s", repo_path, exc)
            continue

        repo_key = str(repo_path)
        current_sig = {
            "head_sha": head_sha,
            "branch": branch,
            "changed_extensions": changed_extensions,
        }

        # Check deduplication against persisted repository state
        if state.get(repo_key) == current_sig:
            continue

        # Scrub secrets from branch and commit subjects
        scrubbed_branch = scrub_secrets(branch)
        scrubbed_commits = [scrub_secrets(c) for c in commits]

        repo_name = repo_path.name
        title = f"git:{repo_name}:{scrubbed_branch}"
        content_text = "\n".join(scrubbed_commits)

        event = EventIn(
            source="git_activity",
            event_type="git_snapshot",
            timestamp=datetime.now(timezone.utc),
            domain_or_app=repo_name,
            title=title,
            content_text=content_text,
            raw_payload={
                "repo_path": repo_key,
                "repo_name": repo_name,
                "branch": scrubbed_branch,
                "head_sha": head_sha,
                "latest_commits": scrubbed_commits,
                "changed_extensions": changed_extensions,
            },
            privacy_tier="local_only",
        )

        try:
            emit_fn(event)
        except Exception as e:
            logger.warning("Error emitting git snapshot event for %s: %s", repo_path, e)
            continue

        state[repo_key] = current_sig
        state_modified = True
        count += 1

    if state_modified:
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = state_path.with_suffix(
                f".tmp.{os.getpid()}.{secrets.token_hex(4)}"
            )
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
            os.replace(tmp_file, state_path)
        except Exception as e:
            logger.warning("Could not atomically save git state to %s: %s", state_path, e)

    return count
