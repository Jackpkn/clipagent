from __future__ import annotations

from collections.abc import Sequence
from html.parser import HTMLParser
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from clipagent.settings import default_state_dir

ScreenCaptureRunner = Callable[[list[str]], int]
URLOpener = Callable[[str, float], tuple[str, bytes]]
PDFTextReader = Callable[[Path], str]

_SENSITIVE_FILE_SUFFIXES = frozenset(
    {".pem", ".key", ".p12", ".pfx", ".kdbx", ".mobileprovision", ".jks"}
)
_SENSITIVE_FILE_NAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "application_default_credentials.json",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
    }
)
_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_READABLE_TEXT_SUFFIXES = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".py",
        ".swift",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".csv",
        ".tsv",
        ".log",
        ".html",
        ".htm",
        ".xml",
        ".sql",
        ".sh",
        ".zsh",
        ".bash",
        ".css",
        ".scss",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".c",
        ".cpp",
        ".cc",
        ".h",
        ".hpp",
        ".rb",
        ".php",
        ".r",
        ".ini",
        ".cfg",
        ".conf",
        ".gradle",
        ".plist",
        ".ipynb",
    }
)

_SCREEN_LOOK_CUE_RE = re.compile(
    r"\b(my screen|on screen|this screen|this window|active window|this page|current page|"
    r"what am i looking at|look at this|what's on screen|whats on screen|visible window)\b",
    re.IGNORECASE,
)
_DEICTIC_CONTEXT_CUE_RE = re.compile(
    r"(?:^(?:explain|summarize|tldr|tl;dr|analyze)$|\b(summarize this|explain this|fix this|reply to this|what is this|read this|analyze this)\b)",
    re.IGNORECASE,
)
_LOCAL_ACTION_ONLY_RE = re.compile(
    r"^(?:undo|pause|resume|open\s+gmail|mute)\b",
    re.IGNORECASE,
)
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }
)
_SKIP_CONTENT_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "iframe"})


def should_auto_capture_screen(instruction: str, *, has_explicit_context: bool) -> bool:
    """Return True if the user's prompt asks to inspect the screen or references 'this' without clipboard context."""
    text = instruction.strip()
    if not text:
        return False
    if _SCREEN_LOOK_CUE_RE.search(text):
        return True
    if not has_explicit_context and _DEICTIC_CONTEXT_CUE_RE.search(text):
        return True
    return False


_SCREEN_MAX_BYTES_BEFORE_DOWNSCALE = 512_000
_SCREEN_DOWNSCALE_MAX_DIM = 1600
_SCREEN_JPEG_QUALITY = 82


def _default_screencapture_runner(cmd: list[str]) -> int:
    proc = subprocess.run(cmd, capture_output=True, timeout=5.0, check=False)
    return proc.returncode


def capture_active_screen_image(
    state_dir: Path | None = None,
    *,
    runner: ScreenCaptureRunner | None = None,
) -> str:
    """Capture a silent macOS screenshot of the current screen, downscaling Retina captures for fast vision inference."""
    root = (state_dir or default_state_dir()).expanduser()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    out_path = root / "screen_look.png"
    jpg_path = root / "screen_look.jpg"
    exec_runner = runner or _default_screencapture_runner
    try:
        rc = exec_runner(["/usr/sbin/screencapture", "-x", str(out_path)])
    except Exception:
        return ""
    if rc != 0 or not out_path.is_file():
        return ""
    try:
        raw_size = out_path.stat().st_size
    except OSError:
        return str(out_path)
    if raw_size > _SCREEN_MAX_BYTES_BEFORE_DOWNSCALE:
        try:
            sips_rc = exec_runner(
                [
                    "/usr/bin/sips",
                    "-s",
                    "format",
                    "jpeg",
                    "-s",
                    "formatOptions",
                    str(_SCREEN_JPEG_QUALITY),
                    "-Z",
                    str(_SCREEN_DOWNSCALE_MAX_DIM),
                    str(out_path),
                    "--out",
                    str(jpg_path),
                ]
            )
            if sips_rc == 0 and jpg_path.is_file() and jpg_path.stat().st_size > 0:
                return str(jpg_path)
        except Exception:
            pass
    return str(out_path)


def extract_single_http_url(text: str) -> str:
    """Return a clean http(s) URL if `text` is a single copied link, else empty string."""
    candidate = text.strip()
    if not candidate or len(candidate) > 2048 or any(ch.isspace() for ch in candidate):
        return ""
    if candidate.startswith("<") and candidate.endswith(">"):
        candidate = candidate[1:-1].strip()
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    return candidate


def _is_public_ip_address(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return False
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    return True


def is_safe_public_url(url: str, *, resolve_dns: bool = False) -> bool:
    """Validate that `url` uses http(s) and does not target localhost, private, or link-local hosts."""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host in {"localhost", "broadcasthost", "metadata.google.internal"} or host.endswith(
        (".localhost", ".local", ".internal", ".home.arpa")
    ):
        return False
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        return _is_public_ip_address(host)
    except ValueError:
        pass
    if "." not in host:
        return False
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme.lower() == "https" else 80))
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            sockaddr = info[4]
            if not sockaddr or not _is_public_ip_address(str(sockaddr[0])):
                return False
    return True


def should_fetch_copied_url(instruction: str) -> bool:
    cleaned = instruction.strip()
    if not cleaned:
        return False
    if _LOCAL_ACTION_ONLY_RE.search(cleaned):
        return False
    return True


class _ReadableHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _SKIP_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if lower == "title":
            self._in_title = True
        elif lower == "li":
            self.chunks.append("\n- ")
        elif lower in _BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_CONTENT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if lower == "title":
            self._in_title = False
        elif self._skip_depth == 0 and lower in _BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if data:
            self.chunks.append(data)


def html_to_readable_text(raw_html: str, *, max_chars: int = 8000) -> tuple[str, str]:
    """Extract `(page_title, clean_body_text)` from raw HTML using stdlib HTMLParser."""
    parser = _ReadableHTMLParser()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        pass
    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()[:180]
    raw_joined = "".join(parser.chunks)
    lines: list[str] = []
    for raw_line in raw_joined.splitlines():
        compact = re.sub(r"[ \t\r\f\v]+", " ", raw_line).strip()
        if compact:
            lines.append(compact)
    body = "\n".join(lines).strip()
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "…"
    return (title, body)


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not is_safe_public_url(resolved, resolve_dns=True):
            raise urllib.error.URLError(f"Blocked unsafe redirect target: {resolved}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _default_url_opener(url: str, timeout: float, max_bytes: int) -> tuple[str, bytes]:
    if not is_safe_public_url(url, resolve_dns=True):
        raise ValueError("Unsafe or non-public URL")
    opener = urllib.request.build_opener(_SafePublicRedirectHandler())
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Tori/1.4",
            "Accept": "text/html,text/markdown,text/plain,application/json;q=0.9,*/*;q=0.4",
        },
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        final_url = getattr(resp, "url", url) or url
        if not is_safe_public_url(str(final_url)):
            raise ValueError("Unsafe final URL")
        ctype = str(resp.headers.get("Content-Type") or "text/html").lower()
        body_bytes = resp.read(max_bytes)
        return (ctype, body_bytes)


def fetch_url_readable_context(
    url: str,
    *,
    timeout: float = 4.0,
    max_bytes: int = 350_000,
    max_chars: int = 8000,
    opener: URLOpener | None = None,
) -> dict[str, str] | None:
    """Safely fetch a public http(s) URL and return `{'url', 'title', 'content'}` or None on failure."""
    clean_url = extract_single_http_url(url)
    if not clean_url or not is_safe_public_url(clean_url):
        return None
    try:
        if opener is not None:
            content_type, raw_bytes = opener(clean_url, timeout)
            raw_bytes = raw_bytes[:max_bytes]
        else:
            content_type, raw_bytes = _default_url_opener(clean_url, timeout, max_bytes)
    except Exception:
        return None

    ctype = content_type.split(";", 1)[0].strip().lower()
    if ctype and not (
        ctype in {"text/html", "application/xhtml+xml", "application/json", "application/xml"}
        or ctype.startswith("text/")
        or ctype.endswith("+json")
        or ctype.endswith("+xml")
    ):
        return None

    decoded = raw_bytes.decode("utf-8", errors="replace")
    if ctype in {"application/json"} or ctype.endswith("+json"):
        try:
            pretty = json.dumps(json.loads(decoded), indent=2, ensure_ascii=False)
        except Exception:
            pretty = decoded.strip()
        content = pretty[:max_chars].rstrip() + ("…" if len(pretty) > max_chars else "")
        if not content:
            return None
        return {"url": clean_url, "title": "JSON Response", "content": content}

    if ctype in {"text/html", "application/xhtml+xml"} or "<html" in decoded[:512].lower():
        title, content = html_to_readable_text(decoded, max_chars=max_chars)
        if not content:
            return None
        return {"url": clean_url, "title": title, "content": content}

    plain = decoded.strip()
    if not plain:
        return None
    if len(plain) > max_chars:
        plain = plain[:max_chars].rstrip() + "…"
    return {"url": clean_url, "title": "", "content": plain}


def is_sensitive_file_path(path: Path) -> bool:
    """Return True if a Finder-copied file looks like a local secret, private key, or `.env` file."""
    name = path.name.lower()
    if name in _SENSITIVE_FILE_NAMES or name.startswith(".env.") or name.endswith(".env"):
        return True
    if name.startswith("id_rsa") or name.startswith("id_ed25519"):
        return True
    return path.suffix.lower() in _SENSITIVE_FILE_SUFFIXES


def _resolve_clipprobe_binary(clipprobe_bin: Path | None = None) -> Path | None:
    if clipprobe_bin is not None:
        return clipprobe_bin if clipprobe_bin.is_file() else None
    candidate = Path(__file__).resolve().parents[2] / "bin" / "clipprobe"
    if candidate.is_file():
        return candidate
    return None


def read_pdf_text_via_clipprobe(
    path: Path,
    *,
    clipprobe_bin: Path | None = None,
    timeout: float = 5.0,
) -> tuple[int, str]:
    """Extract readable PDF text using macOS PDFKit built into `bin/clipprobe --read-pdf`."""
    probe = _resolve_clipprobe_binary(clipprobe_bin)
    if probe is None or not path.is_file():
        return (0, "")
    try:
        proc = subprocess.run(
            [str(probe), "--read-pdf", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return (0, "")
        payload = json.loads(proc.stdout)
        return (int(payload.get("page_count") or 0), str(payload.get("text") or "").strip())
    except Exception:
        return (0, "")


def capture_cursor_context(
    state_dir: Path | None = None,
    *,
    include_crop: bool = True,
    clipprobe_bin: Path | None = None,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Capture Accessibility element + optional tight crop under the macOS mouse cursor."""
    probe = _resolve_clipprobe_binary(clipprobe_bin)
    if probe is None:
        return {}
    cmd = [str(probe), "--cursor-context"]
    if include_crop:
        root = (state_dir or default_state_dir()).expanduser()
        try:
            root.mkdir(parents=True, exist_ok=True)
            cmd.append(str(root / "cursor_crop.png"))
        except OSError:
            pass
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        data = json.loads(proc.stdout)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def format_cursor_context(ctx: dict[str, Any] | None) -> str:
    """Format cursor-under-pointer metadata into a compact prompt context block."""
    if not isinstance(ctx, dict) or ctx.get("blocked"):
        return ""
    fields = [
        ("App", ctx.get("app")),
        ("Window", ctx.get("window_title")),
        ("Element Role", ctx.get("role")),
        ("Pointed Text", ctx.get("element_text")),
        ("Selected Text", ctx.get("selected_text")),
        ("URL", ctx.get("url")),
    ]
    lines = [f"{label}: {str(val).strip()}" for label, val in fields if str(val or "").strip()]
    if not lines:
        return ""
    return "[Cursor Point-and-Ask Context — what the user is pointing at on screen]:\n" + "\n".join(lines)


def extract_copied_files_context(
    file_paths: Sequence[str],
    *,
    max_files: int = 3,
    max_total_chars: int = 10_000,
    pdf_reader: PDFTextReader | None = None,
    clipprobe_bin: Path | None = None,
) -> dict[str, Any]:
    """Read safe text, PDF, directory, or image metadata for Finder-copied files (`⌘C`)."""
    sections: list[str] = []
    labels: list[str] = []
    chosen_image_path = ""
    chosen_image_mime = ""
    remaining = max(400, max_total_chars)

    for raw in file_paths[: max(1, max_files)]:
        cleaned = str(raw).strip()
        if not cleaned:
            continue
        p = Path(cleaned).expanduser()
        if not p.exists():
            continue
        labels.append(p.name)

        if is_sensitive_file_path(p):
            sections.append(
                f"File: {p.name}\nPath: {p}\n"
                f"Content: (Withheld — sensitive credential/key file)"
            )
            continue

        if p.is_dir():
            try:
                children = sorted(
                    c.name for c in p.iterdir() if not c.name.startswith(".")
                )[:25]
                listing = ", ".join(children) if children else "(empty folder)"
                sections.append(f"Directory: {p.name}\nPath: {p}\nEntries: {listing}")
            except OSError:
                sections.append(f"Directory: {p.name}\nPath: {p}")
            continue

        suffix = p.suffix.lower()
        try:
            fsize = p.stat().st_size
        except OSError:
            fsize = 0

        if suffix in _IMAGE_MIME_BY_SUFFIX:
            if not chosen_image_path and 0 < fsize <= 15_000_000:
                chosen_image_path = str(p)
                chosen_image_mime = _IMAGE_MIME_BY_SUFFIX[suffix]
            sections.append(f"Image File: {p.name}\nPath: {p}\nSize: {fsize} bytes")
            continue

        if suffix == ".pdf":
            if fsize > 25_000_000:
                sections.append(
                    f"PDF File: {p.name}\nPath: {p}\nSize: {fsize} bytes (too large for inline extraction)"
                )
                continue
            page_count = 0
            pdf_text = ""
            if pdf_reader is not None:
                pdf_text = (pdf_reader(p) or "").strip()
            else:
                page_count, pdf_text = read_pdf_text_via_clipprobe(p, clipprobe_bin=clipprobe_bin)
            if pdf_text:
                slice_limit = max(300, min(remaining, 8000))
                excerpt = pdf_text[:slice_limit].rstrip()
                if len(pdf_text) > slice_limit:
                    excerpt += "…"
                remaining = max(0, remaining - len(excerpt))
                pages_meta = f" ({page_count} pages)" if page_count > 0 else ""
                sections.append(f"PDF File: {p.name}{pages_meta}\nPath: {p}\nContent:\n{excerpt}")
            else:
                sections.append(
                    f"PDF File: {p.name}\nPath: {p}\nSize: {fsize} bytes (no selectable text extracted)"
                )
            continue

        looks_text_name = suffix in _READABLE_TEXT_SUFFIXES or p.name in {
            "Makefile",
            "Dockerfile",
            "README",
            "LICENSE",
            "CHANGELOG",
        }
        if looks_text_name and fsize <= 2_000_000:
            try:
                raw_bytes = p.read_bytes()[:262_144]
                if b"\x00" not in raw_bytes:
                    decoded = raw_bytes.decode("utf-8", errors="replace").strip()
                    slice_limit = max(300, min(remaining, 6000))
                    excerpt = decoded[:slice_limit].rstrip()
                    if len(decoded) > slice_limit:
                        excerpt += "…"
                    remaining = max(0, remaining - len(excerpt))
                    sections.append(f"File: {p.name}\nPath: {p}\nContent:\n{excerpt}")
                    continue
            except OSError:
                pass

        sections.append(f"File: {p.name}\nPath: {p}\nSize: {fsize} bytes (binary content omitted)")

    return {
        "content": "\n\n---\n\n".join(sections),
        "image_path": chosen_image_path,
        "image_mime_type": chosen_image_mime,
        "labels": labels,
    }
