from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
import urllib.parse

_ISO_DATETIME_RE = re.compile(
    r"\b(\d{4})-(\d{2})-(\d{2})(?:[T\s]+(\d{1,2}):(\d{2}))?\b"
)
_CLOCK_TIME_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
    re.IGNORECASE,
)
_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def escape_applescript(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _extract_clock_hm(text: str) -> tuple[int, int] | None:
    for match in _CLOCK_TIME_RE.finditer(text):
        raw_h, raw_m, meridiem = match.group(1), match.group(2), match.group(3)
        if raw_m is None and meridiem is None:
            continue
        hour = int(raw_h)
        minute = int(raw_m or "0")
        if minute > 59 or hour > 23:
            continue
        if meridiem:
            mer = meridiem.lower()
            if hour < 1 or hour > 12:
                continue
            if mer == "pm" and hour != 12:
                hour += 12
            elif mer == "am" and hour == 12:
                hour = 0
        return (hour, minute)

    lowered = text.lower()
    if "morning" in lowered:
        return (9, 30)
    if "afternoon" in lowered:
        return (14, 0)
    if "evening" in lowered or "tonight" in lowered:
        return (18, 0)
    return None


def parse_event_window(
    due_date: str = "",
    *,
    now: datetime | None = None,
    duration_minutes: int = 30,
) -> tuple[datetime, datetime]:
    anchor = now or datetime.now(timezone.utc)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)

    raw = (due_date or "").strip()
    duration = timedelta(minutes=max(5, duration_minutes))

    iso_match = _ISO_DATETIME_RE.search(raw)
    if iso_match:
        yr, mo, dy = int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3))
        hr = int(iso_match.group(4)) if iso_match.group(4) is not None else 10
        mn = int(iso_match.group(5)) if iso_match.group(5) is not None else 0
        start = datetime(yr, mo, dy, hr, mn, tzinfo=anchor.tzinfo)
        return (start, start + duration)

    lowered = raw.lower()
    day_offset: int | None = None
    if "day after tomorrow" in lowered:
        day_offset = 2
    elif "tomorrow" in lowered:
        day_offset = 1
    elif "today" in lowered or "tonight" in lowered:
        day_offset = 0
    else:
        for name, target_wd in _WEEKDAYS.items():
            if name in lowered:
                delta = (target_wd - anchor.weekday()) % 7
                day_offset = 7 if delta == 0 else delta
                break

    hm = _extract_clock_hm(raw)
    if day_offset is not None or hm is not None:
        base_day = anchor + timedelta(days=day_offset or 0)
        hour, minute = hm if hm is not None else (10, 0)
        start = base_day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if day_offset is None and start <= anchor:
            start += timedelta(days=1)
        return (start, start + duration)

    next_hour = (anchor + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    return (next_hour, next_hour + duration)


def build_google_calendar_url(
    *,
    title: str,
    details: str = "",
    due_date: str = "",
    location: str = "",
    now: datetime | None = None,
    duration_minutes: int = 30,
) -> str:
    start, end = parse_event_window(due_date, now=now, duration_minutes=duration_minutes)
    start_utc = start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    end_utc = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    query: dict[str, str] = {
        "action": "TEMPLATE",
        "text": (title or "Scheduled Event").strip(),
        "dates": f"{start_utc}/{end_utc}",
    }
    if details.strip():
        query["details"] = details.strip()
    if location.strip():
        query["location"] = location.strip()

    encoded = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    return f"https://calendar.google.com/calendar/render?{encoded}"


def build_apple_calendar_script(
    *,
    title: str,
    details: str = "",
    start: datetime,
    end: datetime,
    now: datetime | None = None,
) -> str:
    anchor = now or datetime.now(timezone.utc)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    offset_sec = int((start - anchor).total_seconds())
    duration_sec = max(300, int((end - start).total_seconds()))

    esc_title = escape_applescript(title or "Scheduled Event")
    esc_details = escape_applescript(details or "")
    sign = "+" if offset_sec >= 0 else "-"
    abs_offset = abs(offset_sec)

    return (
        'tell application "Calendar"\n'
        "  if (count of calendars) > 0 then\n"
        "    set targetCal to item 1 of calendars\n"
        f"    set startDate to (current date) {sign} {abs_offset}\n"
        f"    set endDate to startDate + {duration_sec}\n"
        "    tell targetCal\n"
        f'      make new event at end of events with properties {{summary:"{esc_title}", start date:startDate, end date:endDate, description:"{esc_details}"}}\n'
        "    end tell\n"
        "  end if\n"
        "end tell"
    )


_EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\b")

_QUERY_STOPWORDS = {
    "my",
    "the",
    "a",
    "an",
    "file",
    "attach",
    "attached",
    "attachment",
    "find",
    "locate",
    "send",
    "please",
    "with",
    "and",
    "to",
    "in",
    "from",
}

_TEMP_DOWNLOAD_SUFFIXES = {".crdownload", ".download", ".part", ".tmp"}

_SKIP_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".Trash",
    "Library",
    "build",
    "dist",
    "cache",
    "caches",
    ".cache",
    "plugins",
    "vendor",
    "target",
    "out",
    "coverage",
    "Pods",
    "DerivedData",
    "site-packages",
    ".next",
    ".nuxt",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
}
_SKIP_DIR_NAMES_LOWER = {name.lower() for name in _SKIP_DIR_NAMES}


def _is_noise_path(path: Path, roots: Sequence[Path] | None = None) -> bool:
    rel_parts: tuple[str, ...] = path.parts[:-1]
    if roots:
        for r in roots:
            try:
                rel = path.resolve().relative_to(r.resolve())
                rel_parts = rel.parts[:-1]
                break
            except Exception:
                continue
    for part in rel_parts:
        if part.startswith(".") or part.endswith(".app") or part.lower() in _SKIP_DIR_NAMES_LOWER:
            return True
    return False


def extract_first_email(text: str) -> str:
    match = _EMAIL_RE.search(text or "")
    return match.group(1) if match else ""


def build_apple_note_script(*, title: str, body: str = "") -> str:
    """Build AppleScript to create a clean note inside Apple Notes."""
    safe_title = escape_applescript((title or "Tori Note").strip()[:160])
    body_html = (body or "").strip().replace("\n", "<br>")
    safe_body = escape_applescript(f"<h1>{safe_title}</h1><p>{body_html}</p>" if body_html else f"<h1>{safe_title}</h1>")
    return (
        'tell application "Notes"\n'
        f'  make new note at folder "Notes" with properties {{name:"{safe_title}", body:"{safe_body}"}}\n'
        "end tell"
    )


def build_imessage_url(*, recipient: str = "", body: str = "") -> str:
    """Build a safe macOS Messages compose URL (opens draft for review without auto-sending)."""
    target = urllib.parse.quote((recipient or "").strip())
    msg = urllib.parse.quote((body or "").strip())
    if target and msg:
        return f"sms:{target}&body={msg}"
    if target:
        return f"sms:{target}"
    return f"sms:&body={msg}" if msg else "sms:"


def build_gmail_compose_url(
    *,
    to: str = "",
    subject: str = "",
    body: str = "",
) -> str:
    params: list[tuple[str, str]] = [
        ("view", "cm"),
        ("fs", "1"),
    ]
    if to.strip():
        params.append(("to", to.strip()))
    if subject.strip():
        params.append(("su", subject.strip()))
    if body.strip():
        params.append(("body", body.strip()))
    encoded = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return f"https://mail.google.com/mail/?{encoded}"


def _tokenize_words(text: str) -> list[str]:
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [tok for tok in re.split(r"[^a-zA-Z0-9]+", camel_split.lower()) if tok]


def default_attachment_search_dirs(home: Path | None = None) -> list[Path]:
    base = home or Path.home()
    return [
        base / "Downloads",
        base / "Documents",
        base / "Desktop",
    ]


def _walk_shallow_candidates(roots: Sequence[Path], max_depth: int = 4) -> list[Path]:
    results: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        root_str = str(root)
        for dirpath, dirnames, filenames in os.walk(root_str):
            rel = os.path.relpath(dirpath, root_str)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".")
                and not d.endswith(".app")
                and d.lower() not in _SKIP_DIR_NAMES_LOWER
                and depth < max_depth
            ]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                lower_fn = fn.lower()
                if any(lower_fn.endswith(suf) for suf in _TEMP_DOWNLOAD_SUFFIXES):
                    continue
                results.append(Path(dirpath) / fn)
    return results


def _is_deep_code_artifact(path: Path, roots: Sequence[Path]) -> bool:
    name_l = path.name.lower()
    if ".test." in name_l or ".spec." in name_l or name_l.endswith((".map", ".lock")):
        return True
    for r in roots:
        try:
            rel = path.relative_to(r.resolve())
            if len(rel.parts) >= 3 and path.suffix.lower() in {".mjs", ".cjs", ".js", ".ts", ".tsx", ".jsx", ".pyc"}:
                return True
        except Exception:
            continue
    return False


def list_recent_local_files(
    search_dirs: Sequence[Path] | None = None,
    *,
    limit: int = 180,
    max_depth: int = 4,
) -> list[Path]:
    """Return recent user files across Downloads, Documents, and Desktop so Gemini can pick any file semantically."""
    roots = [d for d in (search_dirs if search_dirs is not None else default_attachment_search_dirs()) if d.is_dir()]
    if not roots:
        return []
    scored: list[tuple[int, float, Path]] = []
    seen: set[Path] = set()
    for path in _walk_shallow_candidates(roots, max_depth=max_depth):
        try:
            resolved = path.resolve()
            if resolved in seen or not resolved.is_file():
                continue
            if _is_noise_path(resolved, roots):
                continue
            seen.add(resolved)
            mtime = resolved.stat().st_mtime
        except OSError:
            continue
        tier = 0 if _is_deep_code_artifact(resolved, roots) else 1
        scored.append((tier, mtime, resolved))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [p for _, _, p in scored[: max(1, limit)]]


def _exec_mdfind_cmd(
    cmd: list[str],
    roots: Sequence[Path],
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
) -> list[Path]:
    try:
        if runner is not None:
            rc, out = runner(cmd)
        else:
            if not Path("/usr/bin/mdfind").is_file():
                return []
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            rc = proc.returncode
            out = proc.stdout or ""
    except Exception:
        return []

    if rc != 0 or not out.strip():
        return []
    found: list[Path] = []
    for line in out.splitlines():
        raw_line = line.strip()
        if not raw_line or raw_line.startswith("20"):
            continue
        p = Path(raw_line)
        if p.is_file() and not p.name.startswith(".") and not _is_noise_path(p, roots):
            found.append(p)
    return found


def _run_mdfind_query(
    raw_query: str,
    roots: Sequence[Path],
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
) -> list[Path]:
    tokens = [t for t in _tokenize_words(raw_query) if t not in _QUERY_STOPWORDS]
    clean = " ".join(tokens).strip()
    if not clean or not roots:
        return []
    only_args: list[str] = []
    for r in roots:
        only_args.extend(["-onlyin", str(r)])

    hits = _exec_mdfind_cmd(["/usr/bin/mdfind", *only_args, clean], roots, runner=runner)
    if hits or runner is not None:
        return hits

    seen: dict[Path, None] = {}
    for tok in tokens[:3]:
        if len(tok) < 2:
            continue
        for p in _exec_mdfind_cmd(["/usr/bin/mdfind", *only_args, "-name", tok], roots, runner=None):
            seen[p] = None
    return list(seen.keys())


def resolve_local_attachment(
    *,
    attachment_path: str = "",
    attachment_query: str = "",
    search_dirs: Sequence[Path] | None = None,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
) -> Path | None:
    """Resolve an exact file path chosen by Gemini, or fall back to general Spotlight + filename search."""
    roots = [d for d in (search_dirs if search_dirs is not None else default_attachment_search_dirs()) if d.is_dir()]

    raw_path = (attachment_path or "").strip()
    if raw_path:
        expanded = Path(raw_path).expanduser()
        try:
            if expanded.is_file():
                resolved = expanded.resolve()
                allowed_bases = [*(r.resolve() for r in roots), Path.home().resolve()]
                if any(resolved == b or b in resolved.parents for b in allowed_bases):
                    return resolved
        except OSError:
            pass
        if not attachment_query:
            attachment_query = expanded.name

    raw_q = (attachment_query or "").strip()
    if not raw_q or not roots:
        return None

    query_tokens = [t for t in _tokenize_words(raw_q) if t not in _QUERY_STOPWORDS]
    if not query_tokens:
        query_tokens = _tokenize_words(raw_q)
    if not query_tokens:
        return None

    mdfind_hits = _run_mdfind_query(raw_q, roots, runner=runner)
    mdfind_set: set[Path] = set()
    candidates: dict[Path, None] = {}
    for p in mdfind_hits:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if not _is_noise_path(rp, roots):
            mdfind_set.add(rp)
            candidates[rp] = None
    for p in _walk_shallow_candidates(roots, max_depth=4):
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if not _is_noise_path(rp, roots):
            candidates[rp] = None

    best_key: tuple[int, float] | None = None
    best_path: Path | None = None
    q_lower = raw_q.lower()
    wants_test_file = any(t in {"test", "spec"} for t in query_tokens)

    for path in candidates:
        name_lower = path.name.lower()
        file_tokens = set(_tokenize_words(path.stem)) | set(_tokenize_words(path.suffix))
        matched_token_count = sum(
            1 for qt in query_tokens if qt in file_tokens or (len(qt) >= 3 and qt in name_lower)
        )
        in_spotlight = path in mdfind_set

        if matched_token_count == 0 and not in_spotlight:
            continue

        score = matched_token_count * 35 + (20 if in_spotlight else 0)
        if len(query_tokens) > 1 and matched_token_count == len(query_tokens):
            score += 45
        if name_lower == q_lower or path.stem.lower() == q_lower:
            score += 60
        if not wants_test_file and _is_deep_code_artifact(path, roots):
            score -= 50

        if score <= 0:
            continue

        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0

        candidate_key = (score, mtime)
        if best_key is None or candidate_key > best_key:
            best_key = candidate_key
            best_path = path

    return best_path
