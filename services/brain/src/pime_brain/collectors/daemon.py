"""Daemon runner orchestrating folder backfill, git context, zsh tailing, and app bundle observer."""

from collections.abc import Callable
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any
import urllib.parse
import httpx

from pime_brain.collectors.apps_and_shell import (
    FrontmostAppMonitor,
    ZshHistoryTailer,
    default_frontmost_app_probe,
)
from pime_brain.collectors.files import LocalFileCollector
from pime_brain.collectors.git_ctx import collect_git_snapshots
from pime_brain.config import BrainConfig, load_config
from pime_brain.models import EventIn
from pime_brain.scrubber import scrub_payload, scrub_secrets

logger = logging.getLogger(__name__)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def validate_brain_url(url: str, allowed_host: str = "127.0.0.1") -> str:
    """Validates that brain_url is a permitted loopback or explicitly allowed local config host."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Brain URL scheme '{parsed.scheme}' must be http or https")

    host = parsed.hostname or ""
    if host not in LOOPBACK_HOSTS and host != allowed_host:
        raise ValueError(f"Brain URL host '{host}' is not a permitted loopback or local host")

    return url


def resolve_collector_auth_token(config: BrainConfig) -> str:
    """Discovers bearer auth token following Plan 2 Preflight Ruling 1:

    Resolution order:
    1. config.auth_token (if non-empty)
    2. config.pime_home / "auth_token"
    3. config.pime_home / "brain.token"
    """
    if config.auth_token and config.auth_token.strip():
        return config.auth_token.strip()

    token_file = config.pime_home / "auth_token"
    if token_file.is_file():
        try:
            content = token_file.read_text(encoding="utf-8").strip()
            if content:
                return content
        except OSError as exc:
            logger.debug("Could not read auth_token file: %s", exc)

    brain_token_file = config.pime_home / "brain.token"
    if brain_token_file.is_file():
        try:
            content = brain_token_file.read_text(encoding="utf-8").strip()
            if content:
                return content
        except OSError as exc:
            logger.debug("Could not read brain.token file: %s", exc)

    raise ValueError(
        f"No auth token found in config or at {token_file} or {brain_token_file}"
    )


class CollectorDaemon:
    """Orchestrates local collectors and provides persistent retry spool for Brain ingestion."""

    def __init__(
        self,
        config: BrainConfig | None = None,
        watch_dirs: list[Path] | None = None,
        repo_dirs: list[Path] | None = None,
        history_path: Path | None = None,
        probe_fn: Callable[[], tuple[str, str] | str | None] | None = None,
        post_fn: Callable[[str, dict[str, str], dict[str, Any]], Any] | None = None,
        http_client: httpx.Client | None = None,
        state_dir: Path | None = None,
        max_pending: int = 10000,
    ) -> None:
        self.config = config or load_config()
        self.watch_dirs = [Path(d).expanduser().resolve() for d in (watch_dirs or [])]
        self.repo_dirs = [Path(r).expanduser().resolve() for r in (repo_dirs or [])]

        if history_path is not None:
            self.history_path: Path | None = Path(history_path).expanduser().resolve()
        else:
            default_history = Path.home() / ".zsh_history"
            self.history_path = default_history if default_history.is_file() else None

        self.probe_fn = probe_fn or default_frontmost_app_probe
        self.post_fn = post_fn

        if http_client is not None:
            self.http_client: httpx.Client | None = http_client
            self._owns_client = False
        else:
            self.http_client = None
            self._owns_client = True

        self.max_pending = max_pending

        self.state_dir = Path(
            state_dir or (self.config.pime_home / "collector_state")
        ).expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.spool_file = self.state_dir / "pending_events.json"

        self._spool_lock = threading.Lock()

        # Initialize sub-collectors
        self.file_state_file = self.state_dir / "file_hash_cache.json"
        self.file_collector: LocalFileCollector | None = None
        if self.watch_dirs:
            self.file_collector = LocalFileCollector(
                allowlisted_dirs=self.watch_dirs,
                state_file=self.file_state_file,
                emit_fn=self.enqueue,
            )

        self.git_state_file = self.state_dir / "git_state.json"

        self.zsh_state_file = self.state_dir / "zsh_offset.json"
        self.zsh_tailer: ZshHistoryTailer | None = None
        if self.history_path:
            self.zsh_tailer = ZshHistoryTailer(
                history_path=self.history_path,
                state_file=self.zsh_state_file,
                emit_fn=self.enqueue,
            )

        self.app_monitor = FrontmostAppMonitor(
            probe_fn=self.probe_fn,
            emit_fn=self.enqueue,
        )

    def _get_client(self) -> httpx.Client:
        if self.http_client is None:
            self.http_client = httpx.Client(timeout=10.0)
            self._owns_client = True
        return self.http_client

    def close(self) -> None:
        """Closes owned HTTP client cleanly. Does not close caller-injected client."""
        if self._owns_client and self.http_client is not None:
            try:
                self.http_client.close()
            except Exception as exc:
                logger.debug("Error closing owned httpx.Client: %s", exc)
            self.http_client = None

    def _load_pending(self) -> list[dict[str, Any]]:
        if self.spool_file.is_file():
            try:
                with open(self.spool_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data
            except Exception as exc:
                logger.warning("Could not read spool file %s: %s", self.spool_file, exc)
        return []

    def _save_pending(self, spool: list[dict[str, Any]]) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.state_dir),
                prefix="pending_",
                suffix=".tmp",
                delete=False,
            ) as tf:
                json.dump(spool, tf, indent=2)
                tmp_path = tf.name

            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.spool_file)
        except Exception as exc:
            logger.warning("Could not atomically save spool to %s: %s", self.spool_file, exc)

    def enqueue(self, event: EventIn) -> None:
        """Scrubs secrets client-side and enqueues event into persistent retry spool."""
        scrubbed_title = scrub_secrets(event.title)
        scrubbed_content = scrub_secrets(event.content_text)
        scrubbed_payload = scrub_payload(event.raw_payload)

        event_dict: dict[str, Any] = {
            "source": event.source,
            "event_type": event.event_type,
            "timestamp": event.timestamp.isoformat(),
            "domain_or_app": event.domain_or_app,
            "title": scrubbed_title,
            "content_text": scrubbed_content,
            "raw_payload": scrubbed_payload,
            "privacy_tier": event.privacy_tier,
        }

        with self._spool_lock:
            spool = self._load_pending()
            spool.append(event_dict)
            if len(spool) > self.max_pending:
                evict_count = len(spool) - self.max_pending
                spool = spool[evict_count:]
                logger.warning("Spool exceeded capacity; dropped %d oldest events", evict_count)
            self._save_pending(spool)

    def flush_pending(self) -> int:
        """Flushes spooled events to Brain POST /v1/events with Bearer authorization.

        Preserves unacked events when backend is offline or returns error.
        Releases _spool_lock across network call and reloads pending spool on success.
        """
        with self._spool_lock:
            spool = self._load_pending()
            if not spool:
                return 0

            events_to_send = list(spool)
            batch_len = len(events_to_send)

        try:
            token = resolve_collector_auth_token(self.config)
        except ValueError as exc:
            logger.warning("Cannot flush events: %s", exc)
            return 0

        brain_url = f"http://{self.config.api_host}:{self.config.api_port}/v1/events"
        try:
            validate_brain_url(brain_url, allowed_host=self.config.api_host)
        except ValueError as exc:
            logger.error("Brain URL validation failed: %s", exc)
            return 0

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        json_body = {"events": events_to_send}

        success = False
        try:
            if self.post_fn is not None:
                resp = self.post_fn(brain_url, headers, json_body)
                status = getattr(resp, "status_code", 200)
                success = (200 <= status < 300) or getattr(resp, "is_success", False)
            else:
                client = self._get_client()
                resp = client.post(brain_url, headers=headers, json=json_body, timeout=10.0)
                success = resp.is_success
        except Exception as exc:
            logger.warning("Failed to POST events to Brain (%s): %s", brain_url, exc)
            success = False

        if success:
            with self._spool_lock:
                current_spool = self._load_pending()
                matched_len = 0
                limit = min(len(events_to_send), len(current_spool))
                for candidate in range(limit, 0, -1):
                    if events_to_send[-candidate:] == current_spool[:candidate]:
                        matched_len = candidate
                        break
                new_spool = current_spool[matched_len:]
                self._save_pending(new_spool)
                return batch_len
        else:
            logger.info("Retaining %d unacked events in spool for retry", batch_len)
            return 0

    def run_once(self) -> dict[str, int]:
        """Runs one iteration across file backfill, git context, zsh tailer, app monitor, and flush."""
        files_count = 0
        if self.file_collector:
            try:
                files_count = self.file_collector.run_backfill()
            except Exception as exc:
                logger.warning("Error running file backfill: %s", exc)

        git_count = 0
        if self.repo_dirs:
            try:
                git_count = collect_git_snapshots(
                    repo_dirs=self.repo_dirs,
                    state_file=self.git_state_file,
                    emit_fn=self.enqueue,
                )
            except Exception as exc:
                logger.warning("Error collecting git snapshots: %s", exc)

        zsh_count = 0
        if self.zsh_tailer:
            try:
                zsh_count = self.zsh_tailer.poll_new_commands()
            except Exception as exc:
                logger.warning("Error polling zsh commands: %s", exc)

        app_emitted = 0
        if self.app_monitor:
            try:
                if self.app_monitor.poll():
                    app_emitted = 1
            except Exception as exc:
                logger.warning("Error polling frontmost app: %s", exc)

        flushed = self.flush_pending()

        return {
            "files": files_count,
            "git": git_count,
            "zsh": zsh_count,
            "app": app_emitted,
            "flushed": flushed,
        }

    def run_forever(
        self,
        stop_event: threading.Event | None = None,
        interval_seconds: float = 15.0,
    ) -> None:
        """Runs watchdog thread and periodic collection loop until stop_event is set."""
        if stop_event is None:
            stop_event = threading.Event()

        watch_thread: threading.Thread | None = None
        if self.file_collector and self.watch_dirs:
            watch_thread = threading.Thread(
                target=self.file_collector.watch_loop,
                args=(stop_event,),
                name="pime-file-watcher",
                daemon=True,
            )
            watch_thread.start()

        try:
            while not stop_event.is_set():
                self.run_once()
                stop_event.wait(timeout=interval_seconds)
        finally:
            stop_event.set()
            try:
                if self.app_monitor:
                    self.app_monitor.flush()
                self.flush_pending()
            finally:
                self.close()
                if watch_thread and watch_thread.is_alive():
                    watch_thread.join(timeout=2.0)
