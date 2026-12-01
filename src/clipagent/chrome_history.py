"""Read-only Google Chrome History SQLite reader with client-side privacy denylists.

Zero third-party dependencies (stdlib sqlite3 + shutil + tempfile).
Safely copies Chrome's History DB to a 0600 temp file so Chrome's active lock never
blocks reads, converts Chromium WebKit timestamps, strips tracking/auth params,
extracts search queries, and filters out sensitive/private domains.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import ipaddress
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any, Sequence
import urllib.parse

# Chromium timestamps are microseconds since 1601-01-01 00:00:00 UTC.
_CHROME_EPOCH_OFFSET_US = 11644473600 * 1_000_000

DEFAULT_BROWSER_DENY_DOMAINS: frozenset[str] = frozenset(
    {
        # Webmail & private collaboration
        "mail.google.com",
        "docs.google.com",
        "sheets.google.com",
        "slides.google.com",
        "drive.google.com",
        "calendar.google.com",
        "slack.com",
        "app.slack.com",
        "discord.com",
        "notion.so",
        "outlook.live.com",
        "outlook.office.com",
        "outlook.office365.com",
        "mail.yahoo.com",
        "mail.proton.me",
        "proton.me",
        "protonmail.com",
        "fastmail.com",
        # Password managers & auth portals
        "1password.com",
        "vault.bitwarden.com",
        "bitwarden.com",
        "lastpass.com",
        "dashlane.com",
        "keepersecurity.com",
        "accounts.google.com",
        "auth0.com",
        "okta.com",
        # Banking, tax, payments, medical
        "turbotax.intuit.com",
        "irs.gov",
        "chase.com",
        "bankofamerica.com",
        "wellsfargo.com",
        "citi.com",
        "fidelity.com",
        "vanguard.com",
        "schwab.com",
        "paypal.com",
        "stripe.com",
        "hdfcbank.com",
        "netbanking.hdfcbank.com",
        "icicibank.com",
        "onlinesbi.sbi",
        "axisbank.com",
        "incometax.gov.in",
        "mychart.org",
        "epic.com",
        "kp.org",
        # Localhost
        "localhost",
        "127.0.0.1",
        "0.0.0.0",
    }
)

_SENSITIVE_PARAM_RE = re.compile(
    r"(?:^|_|-)(?:token|key|secret|password|passwd|auth|session|sid|jwt|code|sig|signature|utm_[a-z]+|fbclid|gclid|ref)$",
    re.IGNORECASE,
)

_SEARCH_ENGINE_PARAMS: dict[str, tuple[str, str]] = {
    "google.com": ("google", "q"),
    "google.co.in": ("google", "q"),
    "bing.com": ("bing", "q"),
    "duckduckgo.com": ("duckduckgo", "q"),
    "perplexity.ai": ("perplexity", "q"),
    "search.brave.com": ("brave", "q"),
    "andisearch.com": ("andi", "q"),
}


def _is_private_or_blocked_host(host: str) -> bool:
    clean = host.strip().lower().strip("[]")
    if not clean:
        return True
    if clean in DEFAULT_BROWSER_DENY_DOMAINS:
        return True
    if clean.endswith((".local", ".internal", ".localhost")):
        return True
    if any(clean.startswith(prefix) for prefix in ("login.", "auth.", "sso.", "signin.", "netbanking.")):
        return True
    for denied in DEFAULT_BROWSER_DENY_DOMAINS:
        if clean.endswith("." + denied):
            return True
    try:
        ip = ipaddress.ip_address(clean)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return True
    except ValueError:
        pass
    return False


def sanitize_browser_url(raw_url: str) -> tuple[str, str, str | None, str | None] | None:
    """Validate and sanitize a Chrome URL.

    Returns (clean_url, domain, search_engine, search_query) or None if blocked.
    """
    text = (raw_url or "").strip()
    if not text:
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except Exception:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if parsed.username or parsed.password:
        return None
    host = (parsed.hostname or "").lower()
    if _is_private_or_blocked_host(host):
        return None

    domain = host[4:] if host.startswith("www.") else host
    search_engine: str | None = None
    search_query: str | None = None
    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)

    for suffix, (eng, param_name) in _SEARCH_ENGINE_PARAMS.items():
        if domain == suffix or domain.endswith("." + suffix):
            for k, v in query_pairs:
                if k == param_name and v.strip():
                    search_engine = eng
                    search_query = v.strip()[:300]
                    break
            break

    safe_pairs = [
        (k, v)
        for k, v in query_pairs
        if not _SENSITIVE_PARAM_RE.search(k) and len(v) <= 256
    ]
    clean_query = urllib.parse.urlencode(safe_pairs)
    clean_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, clean_query, ""))
    return (clean_url, domain, search_engine, search_query)


def discover_chrome_history_paths(base_dir: Path | None = None) -> list[Path]:
    """Locate Google Chrome History SQLite files across macOS profiles (most recently modified first)."""
    chrome_root = base_dir or (Path.home() / "Library" / "Application Support" / "Google" / "Chrome")
    if not chrome_root.is_dir():
        return []
    found: list[tuple[float, Path]] = []
    for candidate_name in ("Default",):
        hist = chrome_root / candidate_name / "History"
        if hist.is_file():
            try:
                found.append((hist.stat().st_mtime, hist))
            except OSError:
                pass
    try:
        for child in chrome_root.iterdir():
            if child.is_dir() and child.name.startswith("Profile "):
                hist = child / "History"
                if hist.is_file():
                    try:
                        found.append((hist.stat().st_mtime, hist))
                    except OSError:
                        pass
    except OSError:
        pass
    found.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in found]


def _chrome_time_to_dt(chrome_us: int) -> datetime:
    unix_us = int(chrome_us) - _CHROME_EPOCH_OFFSET_US
    if unix_us <= 0:
        return datetime(1970, 1, 1, tzinfo=timezone.utc)
    return datetime.fromtimestamp(unix_us / 1_000_000.0, tz=timezone.utc)


def _dt_to_chrome_time(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1_000_000) + _CHROME_EPOCH_OFFSET_US


def _read_single_history_db(
    db_path: Path,
    *,
    since_chrome_us: int,
    max_rows: int,
) -> tuple[list[tuple[int, str, str, int]], str | None]:
    """Copy a Chrome History SQLite DB to a 0700 temp dir and read recent rows safely.

    Returns (rows, error_reason). Distinguishes macOS TCC PermissionError from empty history.
    """
    tmp_dir = tempfile.mkdtemp(prefix="tori_chrome_")
    try:
        try:
            os.chmod(tmp_dir, 0o700)
        except OSError:
            pass
        tmp_db = Path(tmp_dir) / "History"
        shutil.copy2(db_path, tmp_db)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.is_file():
                try:
                    shutil.copy2(sidecar, Path(f"{tmp_db}{suffix}"))
                except OSError:
                    pass
        conn = sqlite3.connect(str(tmp_db), timeout=2.0)
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT last_visit_time, url, title, visit_count
                FROM urls
                WHERE last_visit_time >= ?
                ORDER BY last_visit_time DESC
                LIMIT ?;
                """,
                (since_chrome_us, int(max_rows)),
            )
            return (
                [(int(r[0]), str(r[1] or ""), str(r[2] or ""), int(r[3] or 1)) for r in cur.fetchall()],
                None,
            )
        finally:
            conn.close()
    except PermissionError:
        return ([], f"permission_denied:{db_path}")
    except (OSError, sqlite3.Error) as exc:
        return ([], f"read_error:{exc}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def read_chrome_history_detailed(
    *,
    query: str = "",
    hours: int = 72,
    limit: int = 15,
    history_paths: Sequence[Path] | None = None,
) -> dict[str, Any]:
    """Return privacy-filtered Chrome history plus diagnostic status if macOS TCC blocked access."""
    paths = list(history_paths) if history_paths is not None else discover_chrome_history_paths()
    if not paths:
        return {"items": [], "permission_denied": False, "note": "No Google Chrome History database found."}

    eff_hours = max(1, min(int(hours), 24 * 365))
    since_dt = datetime.now(timezone.utc) - timedelta(hours=eff_hours)
    since_chrome = _dt_to_chrome_time(since_dt)

    q_tokens = [
        tok
        for part in re.split(r"[\s\.,;:!?\"'()\[\]{}<>/\\|`~@#$%^&*+=।。！？、]+", query.lower())
        for tok in [part.strip("-_")]
        if tok and (len(tok) >= 2 or ord(tok[0]) > 127)
    ]
    scan_limit = max(int(limit) * 12, 200) if q_tokens else max(int(limit) * 4, 80)

    raw_rows: list[tuple[int, str, str, int]] = []
    errors: list[str] = []
    for path in paths[:3]:
        rows, err = _read_single_history_db(path, since_chrome_us=since_chrome, max_rows=scan_limit)
        raw_rows.extend(rows)
        if err:
            errors.append(err)

    raw_rows.sort(key=lambda item: item[0], reverse=True)

    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for visit_us, raw_url, raw_title, visit_count in raw_rows:
        sanitized = sanitize_browser_url(raw_url)
        if sanitized is None:
            continue
        clean_url, domain, search_engine, search_query = sanitized
        if clean_url in seen_urls:
            continue
        title = " ".join(raw_title.split()).strip()[:180] or domain
        if q_tokens:
            haystack = f"{domain} {title} {clean_url} {search_query or ''}".lower()
            if not any(tok in haystack for tok in q_tokens):
                continue
        seen_urls.add(clean_url)
        dt = _chrome_time_to_dt(visit_us)
        results.append(
            {
                "source": "browser_search" if search_query else "browser_visit",
                "event_type": "search" if search_query else "page_visit",
                "timestamp": dt.isoformat(),
                "domain": domain,
                "title": title,
                "url": clean_url,
                "search_engine": search_engine,
                "search_query": search_query,
                "visit_count": visit_count,
            }
        )
        if len(results) >= int(limit):
            break

    perm_denied = any(e.startswith("permission_denied:") for e in errors)
    note = ""
    if perm_denied and not results:
        note = (
            "macOS blocked direct read access to Google Chrome History (Operation not permitted). "
            "Grant Full Disk Access to Tori/Terminal in System Settings -> Privacy & Security -> Full Disk Access, "
            "or load extensions/browser/dist in Chrome with `pime-brain serve` running."
        )
    return {"items": results, "permission_denied": perm_denied, "note": note}


def read_chrome_history(
    *,
    query: str = "",
    hours: int = 72,
    limit: int = 15,
    history_paths: Sequence[Path] | None = None,
) -> list[dict[str, Any]]:
    """Return privacy-filtered recent Google Chrome visits & searches, newest first."""
    return list(
        read_chrome_history_detailed(
            query=query,
            hours=hours,
            limit=limit,
            history_paths=history_paths,
        )["items"]
    )
