"""Laptop file indexer, PDF/CV extractor, secret filter, and watchdog observer."""

from collections.abc import Callable
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import pypdf
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from pime_brain.models import EventIn
from pime_brain.scrubber import scrub_secrets

logger = logging.getLogger(__name__)

BLOCKED_DIR_OR_PART_NAMES = frozenset({
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".docker",
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".ds_store",
})

PRIVATE_KEY_EXTENSIONS = frozenset({
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".ppk",
})

PRIVATE_KEY_PREFIXES = (
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
)

BLOCKED_EXACT_FILENAMES = frozenset({
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "cargo.lock",
    "composer.lock",
})

SUPPORTED_EXTENSIONS = frozenset({
    ".md",
    ".txt",
    ".pdf",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".json",
    ".yaml",
    ".yml",
    ".rst",
    ".csv",
})

SENSITIVE_KEYWORDS_REGEX = re.compile(
    r"(?i)\b("
    r"bank|banks|banking|statement|statements|bankstatement|bankstatements|"
    r"tax|taxes|taxation|"
    r"w-?2|1099|ssn|"
    r"passport|passports|"
    r"payroll|payrolls|payslip|payslips|"
    r"secret|secrets|"
    r"credential|credentials|"
    r"password|passwords|"
    r"token|tokens"
    r")\b"
)


def is_env_variant(name: str) -> bool:
    """Returns True if string matches any .env prefix, infix, or suffix pattern."""
    s_lower = name.lower()
    return (
        s_lower == ".env"
        or s_lower.startswith(".env.")
        or s_lower.startswith(".env_")
        or s_lower.endswith(".env")
        or ".env." in s_lower
        or ".env_" in s_lower
    )


def is_excluded_local_path(
    path: Path,
    allowlisted_roots: list[Path] | None = None,
) -> bool:
    """Returns True if path violates allowlist containment, symlink traversal, or privacy denylists.

    Inspects BOTH lexical path and canonical resolved target against allowlists and denylists.
    """
    try:
        path_parent_res = path.expanduser().parent.resolve()
        path_lexical = path_parent_res / path.name
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError):
        return True

    matched_root: Path | None = None
    if allowlisted_roots:
        contained = False
        for root in allowlisted_roots:
            try:
                root_res = root.resolve()
                # Bidirectional containment guard:
                # Require BOTH lexical parent confinement AND canonical target confinement.
                if path_lexical.is_relative_to(root_res) and resolved.is_relative_to(root_res):
                    contained = True
                    matched_root = root_res
                    break
            except (OSError, RuntimeError, ValueError):
                continue
        if not contained:
            return True

    # Critical: inspect BOTH raw path AND canonical resolved target against ALL denylists
    targets = [path, resolved] if path != resolved else [path]

    for t in targets:
        name_lower = t.name.lower()
        stem_lower = t.stem.lower()
        ext_lower = t.suffix.lower()

        # 1. .env variants on filename
        if is_env_variant(name_lower):
            return True

        # 2. Exact blocked filenames
        if name_lower in BLOCKED_EXACT_FILENAMES:
            return True

        # 3. Minified / source map files
        if name_lower.endswith(".min.js") or name_lower.endswith(".min.css") or name_lower.endswith(".map"):
            return True

        # 4. Private key extensions
        if ext_lower in PRIVATE_KEY_EXTENSIONS:
            return True

        # 5. Private key prefixes
        for prefix in PRIVATE_KEY_PREFIXES:
            if (
                name_lower == prefix
                or stem_lower == prefix
                or name_lower.startswith(f"{prefix}.")
                or stem_lower.startswith(f"{prefix}_")
                or stem_lower.startswith(f"{prefix}-")
            ):
                return True

        # 6. Sensitive keywords in filename/stem
        norm_name = re.sub(r"[-_.]+", " ", name_lower)
        norm_stem = re.sub(r"[-_.]+", " ", stem_lower)
        if (
            SENSITIVE_KEYWORDS_REGEX.search(norm_name)
            or SENSITIVE_KEYWORDS_REGEX.search(norm_stem)
            or SENSITIVE_KEYWORDS_REGEX.search(name_lower)
            or SENSITIVE_KEYWORDS_REGEX.search(stem_lower)
        ):
            return True

        # 7. Check directory path components
        parts_to_scan: list[str] = []
        if matched_root is not None:
            try:
                parts_to_scan = [p.lower() for p in t.resolve().relative_to(matched_root).parts]
            except Exception:
                parts_to_scan = [p.lower() for p in t.parts]
        else:
            parts_to_scan = [p.lower() for p in t.parts]

        for part in parts_to_scan:
            if part in BLOCKED_DIR_OR_PART_NAMES:
                return True
            if is_env_variant(part):
                return True
            norm_part = re.sub(r"[-_.]+", " ", part)
            if SENSITIVE_KEYWORDS_REGEX.search(norm_part) or SENSITIVE_KEYWORDS_REGEX.search(part):
                return True

    return False


def extract_pdf_text(path: Path, content_bytes: bytes, max_chars: int) -> str | None:
    """Extracts text from PDF bytes catching corrupt or encrypted PDF exceptions safely."""
    try:
        reader = pypdf.PdfReader(io.BytesIO(content_bytes))
        if reader.is_encrypted:
            try:
                decrypt_res = reader.decrypt("")
                if decrypt_res == 0:
                    logger.warning("PDF %s is encrypted and cannot be decrypted without password", path)
                    return None
            except Exception:
                logger.warning("PDF %s decryption failed", path)
                return None

        pages_text: list[str] = []
        total_len = 0
        for page in reader.pages:
            try:
                page_text = page.extract_text() or ""
            except Exception as e:
                logger.warning("Error reading page in PDF %s: %s", path, e)
                continue
            if page_text:
                pages_text.append(page_text)
                total_len += len(page_text)
                if total_len >= max_chars:
                    break
        return "\n\n".join(pages_text)
    except (
        pypdf.errors.PdfReadError,
        pypdf.errors.FileNotDecryptedError,
        OSError,
        ValueError,
        KeyError,
        Exception,
    ) as exc:
        logger.warning("Failed to extract text from PDF %s: %s", path, exc)
        return None


def extract_file_text(path: Path, content_bytes: bytes, max_chars: int) -> str | None:
    """Extracts text from in-memory bytes with strict UTF-8 decoding for non-PDFs."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf_text(path, content_bytes, max_chars)
    try:
        return content_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        logger.warning("File %s is not valid UTF-8 text: %s", path, exc)
        return None


class _FileEventHandler(FileSystemEventHandler):
    """Internal Watchdog event handler dispatching changes to LocalFileCollector."""

    def __init__(self, collector: "LocalFileCollector") -> None:
        super().__init__()
        self.collector = collector

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.collector.process_path(Path(event.src_path))

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.collector.process_path(Path(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory and hasattr(event, "dest_path"):
            self.collector.process_path(Path(event.dest_path))


class LocalFileCollector:
    """Collector for allowlisted local folder backfills and watchdog file events."""

    def __init__(
        self,
        allowlisted_dirs: list[Path],
        state_file: Path,
        emit_fn: Callable[[EventIn], None],
        max_file_bytes: int = 5 * 1024 * 1024,
        max_chars: int = 12000,
    ) -> None:
        self.allowlisted_dirs = [Path(d).expanduser().resolve() for d in allowlisted_dirs]
        self.state_file = Path(state_file).expanduser().resolve()
        self.emit_fn = emit_fn
        self.max_file_bytes = max_file_bytes
        self.max_chars = max_chars
        self._lock = threading.Lock()
        self._cache: dict[str, str] = self._load_state()

    def _load_state(self) -> dict[str, str]:
        if self.state_file.is_file():
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return {str(k): str(v) for k, v in data.items()}
            except Exception as e:
                logger.warning("Could not load state from %s: %s", self.state_file, e)
        return {}

    def _save_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = self.state_file.with_suffix(
                f".tmp.{os.getpid()}.{secrets.token_hex(4)}"
            )
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, indent=2)
            os.replace(tmp_file, self.state_file)
        except Exception as e:
            logger.warning("Could not atomically save state to %s: %s", self.state_file, e)

    def process_path(self, path: Path) -> bool:
        """Processes a single file path; returns True if an event was newly emitted."""
        with self._lock:
            if is_excluded_local_path(path, self.allowlisted_dirs):
                return False

            try:
                if not path.is_file():
                    return False
            except OSError:
                return False

            ext = path.suffix.lower()
            if ext not in SUPPORTED_EXTENSIONS:
                return False

            try:
                st = path.stat()
                size = st.st_size
                if size > self.max_file_bytes:
                    return False
                content_bytes = path.read_bytes()
            except OSError:
                return False

            digest = hashlib.sha256(content_bytes).hexdigest()
            try:
                resolved_str = str(path.resolve())
            except Exception:
                resolved_str = str(path)

            if self._cache.get(resolved_str) == digest:
                return False

            raw_text = extract_file_text(path, content_bytes, self.max_chars)
            if raw_text is None:
                return False

            raw_text = raw_text[: self.max_chars]
            scrubbed_content = scrub_secrets(raw_text)
            scrubbed_title = scrub_secrets(path.name)

            event = EventIn(
                source="laptop_file",
                event_type="file_indexed",
                timestamp=datetime.now(timezone.utc),
                domain_or_app="local_fs",
                title=scrubbed_title,
                content_text=scrubbed_content,
                raw_payload={
                    "path": resolved_str,
                    "sha256": digest,
                    "ext": ext,
                    "size": size,
                },
                privacy_tier="local_only",
            )

            try:
                self.emit_fn(event)
            except Exception as e:
                logger.warning("Error emitting event for %s: %s", path, e)
                return False

            self._cache[resolved_str] = digest
            self._save_state()
            return True

    def run_backfill(self) -> int:
        """Scans allowlisted directories cleanly and emits events for new or updated files."""
        count = 0
        for root_dir in self.allowlisted_dirs:
            if not root_dir.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(str(root_dir), followlinks=False):
                current_dir = Path(dirpath)
                # Prune excluded directories to avoid traversing forbidden subtrees
                dirnames[:] = [
                    d
                    for d in dirnames
                    if not is_excluded_local_path(current_dir / d, self.allowlisted_dirs)
                ]
                for filename in filenames:
                    file_path = current_dir / filename
                    if self.process_path(file_path):
                        count += 1
        return count

    def watch_loop(
        self,
        stop_event: threading.Event,
        poll_interval: float = 0.25,
    ) -> None:
        """Runs watchdog observer on existing allowlisted dirs until stop_event is set."""
        observer = Observer()
        scheduled_any = False
        handler = _FileEventHandler(self)

        for d in self.allowlisted_dirs:
            if d.is_dir():
                try:
                    observer.schedule(handler, str(d), recursive=True)
                    scheduled_any = True
                except Exception as e:
                    logger.warning("Could not schedule watchdog observer for %s: %s", d, e)

        if scheduled_any:
            observer.start()

        try:
            while not stop_event.wait(poll_interval):
                pass
        finally:
            if scheduled_any:
                try:
                    observer.stop()
                    observer.join(timeout=3.0)
                except Exception as e:
                    logger.warning("Error stopping observer: %s", e)
