"""Local-first universal autofill vault, matcher, security filter, and smart fill."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable
from urllib.parse import urlparse

from clipagent.local_memory import _extract_search_tokens, scrub_local_secrets
from clipagent.settings import default_state_dir, load_user_settings, save_user_settings

MAX_DOMAIN_HINTS = 12
DEFAULT_MATCH_MIN_SCORE = 0.55

_HARD_BLOCKED_APPS = (
    "1password",
    "bitwarden",
    "keychain access",
    "passwords",
    "keepassxc",
    "dashlane",
    "lastpass",
)

_INCOGNITO_MARKERS = (
    "incognito",
    "private browsing",
    "inprivate",
    "private window",
)

_SENSITIVE_FIELD_RE = re.compile(
    r"(?i)(?:\b(?:password|passwd|passcode|passphrase|otp|totp|2fa|mfa|"
    r"cvv|cvc|csc|ssn|iban|swift|bic|secret|token|apikey|bearer|pwd)\b|"
    r"cc[-_ ]?(?:number|csc|exp)|card[-_ ]?number|credit[-_ ]?card|"
    r"debit[-_ ]?card|verification[-_ ]?code|security[-_ ]?code|"
    r"one[-_ ]?time[-_ ]?(?:code|passcode|password)|social[-_ ]?security|"
    r"routing[-_ ]?number|account[-_ ]?number|api[-_ ]?key|access[-_ ]?key|"
    r"private[-_ ]?key|secret[-_ ]?key|\batm[-_ ]?pin\b|\bsecurity[-_ ]?pin\b|"
    r"(?<!postal\s)(?<!zip\s)(?<!india\s)\bpin\b)"
)

_NON_PROFILE_FIELD_RE = re.compile(
    r"(?i)\b(?:subject|issue|ticket|pull\s*request|pr\s*title|commit|"
    r"search|query|filter|message|comment|reply|chat|prompt|"
    r"address\s*and\s*search|enter\s*address|enter\s*url|"
    r"repository|repo|branch|folder|directory|filename|file\s*name|"
    r"project\s*name|ip\s*address|mac\s*address|wallet\s*address|dns|server)\b"
)

CANONICAL_LABELS: dict[str, str] = {
    "email": "Email",
    "full_name": "Full Name",
    "first_name": "First Name",
    "last_name": "Last Name",
    "phone": "Phone",
    "username": "Username",
    "organization": "Company",
    "job_title": "Job Title",
    "street_address": "Street Address",
    "address_line2": "Address Line 2",
    "city": "City",
    "state": "State",
    "postal_code": "Postal Code",
    "country": "Country",
    "website": "Website",
    "github_url": "GitHub",
    "linkedin_url": "LinkedIn",
    "twitter_url": "X / Twitter",
    "bio": "Bio",
}

CANONICAL_FIELD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github_url", re.compile(r"(?i)\bgithub\b")),
    ("linkedin_url", re.compile(r"(?i)\blinkedin\b")),
    ("twitter_url", re.compile(r"(?i)\b(?:twitter|x\.com|x\s*handle|twitter\s*handle)\b")),
    ("email", re.compile(r"(?i)\b(?:e[-_ ]?mail|email[-_ ]?address)\b")),
    ("first_name", re.compile(r"(?i)\b(?:given[-_ ]?name|first[-_ ]?name|fname)\b")),
    ("last_name", re.compile(r"(?i)\b(?:family[-_ ]?name|last[-_ ]?name|surname|lname)\b")),
    ("username", re.compile(r"(?i)\b(?:user[-_ ]?name|handle|login[-_ ]?id)\b")),
    (
        "full_name",
        re.compile(r"(?i)\b(?:full[-_ ]?name|your[-_ ]?name|contact[-_ ]?name|display[-_ ]?name)\b"),
    ),
    ("phone", re.compile(r"(?i)\b(?:tel|telephone|phone|mobile|cell|whatsapp)\b")),
    ("job_title", re.compile(r"(?i)\b(?:job[-_ ]?title|organization[-_ ]?title|designation|current[-_ ]?role)\b")),
    ("organization", re.compile(r"(?i)\b(?:organization|organisation|company|employer|workplace|startup)\b")),
    ("address_line2", re.compile(r"(?i)\b(?:address[-_ ]?line[-_ ]?2|address2|apt|suite|apartment|unit)\b")),
    (
        "street_address",
        re.compile(r"(?i)\b(?:street[-_ ]?address|address[-_ ]?line[-_ ]?1|address1|street|mailing[-_ ]?address)\b"),
    ),
    ("postal_code", re.compile(r"(?i)\b(?:postal[-_ ]?code|zip[-_ ]?code|zip|postcode|pin[-_ ]?code|pincode)\b")),
    ("city", re.compile(r"(?i)\b(?:city|town|address[-_ ]?level2)\b")),
    ("state", re.compile(r"(?i)\b(?:state|province|region|address[-_ ]?level1)\b")),
    ("country", re.compile(r"(?i)\b(?:country|country[-_ ]?name|nation)\b")),
    ("website", re.compile(r"(?i)\b(?:website|portfolio|homepage|personal[-_ ]?(?:site|url)|blog[-_ ]?url)\b")),
    ("bio", re.compile(r"(?i)\b(?:short[-_ ]?bio|about[-_ ]?(?:me|you|yourself)|bio|headline)\b")),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_key(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return cleaned[:64]


def _normalize_value_for_dedupe(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _hash_value(value: str) -> str:
    return hashlib.sha256(_normalize_value_for_dedupe(value).encode("utf-8")).hexdigest()


def extract_url_host(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        host = (urlparse(raw).hostname or "").strip().lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _passes_luhn_card_check(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw or any(ch.isalpha() for ch in raw):
        return False
    digits = re.sub(r"[\s\-]", "", raw)
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return (total % 10) == 0


def is_sensitive_value(value: str) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return False
    if _passes_luhn_card_check(raw):
        return True
    if scrub_local_secrets(raw) != raw:
        return True
    return False


def _combined_field_metadata(field_ctx: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "dom_id",
        "dom_classes",
        "placeholder",
        "title",
        "description",
        "linked_label",
        "help",
        "label",
    ):
        val = field_ctx.get(key)
        if isinstance(val, list):
            parts.extend(str(item).strip() for item in val if str(item).strip())
        elif val:
            s = str(val).strip()
            if s:
                parts.append(s)
    return " ".join(parts).strip()


def _expand_identifier_tokens(text: str) -> str:
    expanded = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    expanded = re.sub(r"[_\-]+", " ", expanded)
    return " ".join(expanded.split())


def is_sensitive_field(field_ctx: dict[str, Any]) -> bool:
    if not isinstance(field_ctx, dict):
        return True
    if bool(field_ctx.get("is_secure")):
        return True
    role = str(field_ctx.get("role") or "").strip()
    subrole = str(field_ctx.get("subrole") or "").strip()
    if role == "AXSecureTextField" or subrole == "AXSecureTextField":
        return True

    app_name = str(field_ctx.get("app") or "").strip().lower()
    bundle_id = str(field_ctx.get("bundle_id") or "").strip().lower()
    if any(b in app_name or b in bundle_id for b in _HARD_BLOCKED_APPS):
        return True

    win_title = str(field_ctx.get("window_title") or "").strip().lower()
    if any(marker in win_title for marker in _INCOGNITO_MARKERS):
        return True

    meta = _combined_field_metadata(field_ctx)
    if meta:
        expanded = _expand_identifier_tokens(meta)
        if _SENSITIVE_FIELD_RE.search(meta) or _SENSITIVE_FIELD_RE.search(expanded):
            return True
    return False


def resolve_canonical_field_key(field_ctx: dict[str, Any]) -> str:
    if is_sensitive_field(field_ctx):
        return ""
    meta = _combined_field_metadata(field_ctx)
    if not meta:
        return ""
    if _NON_PROFILE_FIELD_RE.search(meta):
        return ""

    # Normalize camelCase / snake_case / hyphenated DOM ids into space-separated tokens too.
    expanded = re.sub(r"([a-z])([A-Z])", r"\1 \2", meta)
    expanded = re.sub(r"[_\-]+", " ", expanded)

    for canonical, pat in CANONICAL_FIELD_PATTERNS:
        if pat.search(meta) or pat.search(expanded):
            return canonical

    # Standalone "name" only when unambiguous (no repo/file/company/project/user qualifier)
    if re.search(r"(?i)^\s*name\s*[*:]?\s*$", expanded):
        return "full_name"
    # Standalone "address" when not email/ip/mac/wallet
    if re.search(r"(?i)\baddress\b", expanded) and not re.search(
        r"(?i)\b(?:e[-_ ]?mail|ip|mac|wallet|btc|eth|crypto|url|web)\b",
        expanded,
    ):
        return "street_address"
    return ""


def _fts_query_safe(text: str) -> str:
    tokens = _extract_search_tokens(text)
    if not tokens:
        return ""
    safe = [t.replace('"', "").strip() for t in tokens]
    safe = [t for t in safe if t]
    if not safe:
        return ""
    return " OR ".join(f'"{t}"*' for t in safe[:10])


def _row_to_entry(row: sqlite3.Row) -> dict[str, Any]:
    try:
        aliases = json.loads(row["aliases"] or "[]")
        if not isinstance(aliases, list):
            aliases = []
    except json.JSONDecodeError:
        aliases = []
    try:
        domain_hints = json.loads(row["domain_hints"] or "[]")
        if not isinstance(domain_hints, list):
            domain_hints = []
    except json.JSONDecodeError:
        domain_hints = []
    return {
        "id": int(row["id"]),
        "field_key": str(row["field_key"]),
        "label": str(row["label"]),
        "value": str(row["value"]),
        "aliases": [str(a) for a in aliases if str(a).strip()],
        "profile": str(row["profile"] or "personal"),
        "domain_hints": [str(d) for d in domain_hints if str(d).strip()],
        "use_count": int(row["use_count"] or 0),
        "last_used_at": str(row["last_used_at"] or ""),
        "source": str(row["source"] or "manual"),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def _merge_domain_hints_lru(existing: list[str], incoming: list[str]) -> list[str]:
    ordered: list[str] = []
    for raw in [*existing, *incoming]:
        clean = extract_url_host(raw) if "://" in raw or "/" in raw else str(raw).strip().lower()
        if not clean:
            continue
        if clean in ordered:
            ordered.remove(clean)
        ordered.append(clean)
    return ordered[-MAX_DOMAIN_HINTS:]


class AutofillStore:
    """Thread-safe local SQLite + FTS5 autofill vault inside ~/.tori/memory.db."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is not None:
            self.db_path = Path(db_path).expanduser()
        else:
            self.db_path = default_state_dir() / "memory.db"
        self._lock = threading.RLock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._lock:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    PRAGMA journal_mode=WAL;
                    PRAGMA synchronous=NORMAL;

                    CREATE TABLE IF NOT EXISTS autofill_entries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        field_key TEXT NOT NULL,
                        label TEXT NOT NULL,
                        value TEXT NOT NULL,
                        aliases TEXT NOT NULL DEFAULT '[]',
                        profile TEXT NOT NULL DEFAULT 'personal',
                        domain_hints TEXT NOT NULL DEFAULT '[]',
                        use_count INTEGER NOT NULL DEFAULT 0,
                        last_used_at TEXT,
                        source TEXT NOT NULL DEFAULT 'manual',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE VIRTUAL TABLE IF NOT EXISTS autofill_entries_fts USING fts5(
                        field_key,
                        label,
                        aliases,
                        domain_hints,
                        value,
                        content='autofill_entries',
                        content_rowid='id',
                        tokenize='unicode61'
                    );

                    CREATE TRIGGER IF NOT EXISTS autofill_entries_ai AFTER INSERT ON autofill_entries BEGIN
                        INSERT INTO autofill_entries_fts(rowid, field_key, label, aliases, domain_hints, value)
                        VALUES (new.id, new.field_key, new.label, new.aliases, new.domain_hints, new.value);
                    END;

                    CREATE TRIGGER IF NOT EXISTS autofill_entries_ad AFTER DELETE ON autofill_entries BEGIN
                        INSERT INTO autofill_entries_fts(autofill_entries_fts, rowid, field_key, label, aliases, domain_hints, value)
                        VALUES ('delete', old.id, old.field_key, old.label, old.aliases, old.domain_hints, old.value);
                    END;

                    CREATE TRIGGER IF NOT EXISTS autofill_entries_au AFTER UPDATE ON autofill_entries BEGIN
                        INSERT INTO autofill_entries_fts(autofill_entries_fts, rowid, field_key, label, aliases, domain_hints, value)
                        VALUES ('delete', old.id, old.field_key, old.label, old.aliases, old.domain_hints, old.value);
                        INSERT INTO autofill_entries_fts(rowid, field_key, label, aliases, domain_hints, value)
                        VALUES (new.id, new.field_key, new.label, new.aliases, new.domain_hints, new.value);
                    END;

                    CREATE TABLE IF NOT EXISTS autofill_dismissals (
                        field_key TEXT NOT NULL,
                        value_hash TEXT NOT NULL,
                        dismissed_at TEXT NOT NULL,
                        PRIMARY KEY (field_key, value_hash)
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass

    def add_or_update(
        self,
        field_key: str,
        value: str,
        *,
        label: str = "",
        aliases: list[str] | None = None,
        profile: str = "personal",
        domain_hints: list[str] | None = None,
        source: str = "manual",
    ) -> dict[str, Any]:
        norm_key = _normalize_key(field_key)
        clean_val = str(value or "").strip()
        if not norm_key or not clean_val:
            raise ValueError("field_key and value must be non-empty")
        if is_sensitive_field({"label": label or norm_key, "dom_id": norm_key}):
            raise ValueError("Refusing to store sensitive autofill field")
        if is_sensitive_value(clean_val):
            raise ValueError("Refusing to store sensitive value (secret or payment card)")

        clean_profile = (str(profile or "personal").strip().lower() or "personal")[:32]
        clean_label = str(label or "").strip() or CANONICAL_LABELS.get(
            norm_key, norm_key.replace("_", " ").title()
        )
        clean_aliases = sorted(
            {str(a).strip() for a in (aliases or []) if str(a).strip()}
        )
        clean_domains = _merge_domain_hints_lru([], list(domain_hints or []))
        now = _utc_now_iso()
        dedupe_val = _normalize_value_for_dedupe(clean_val)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM autofill_entries WHERE field_key = ? AND profile = ?",
                    (norm_key, clean_profile),
                ).fetchall()
                existing_match: sqlite3.Row | None = None
                for row in rows:
                    if _normalize_value_for_dedupe(row["value"]) == dedupe_val:
                        existing_match = row
                        break

                if existing_match is not None:
                    entry = _row_to_entry(existing_match)
                    merged_aliases = sorted({*entry["aliases"], *clean_aliases})
                    merged_domains = _merge_domain_hints_lru(entry["domain_hints"], clean_domains)
                    conn.execute(
                        """
                        UPDATE autofill_entries
                        SET label = ?, value = ?, aliases = ?, domain_hints = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            clean_label,
                            clean_val,
                            json.dumps(merged_aliases, ensure_ascii=False),
                            json.dumps(merged_domains, ensure_ascii=False),
                            now,
                            entry["id"],
                        ),
                    )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM autofill_entries WHERE id = ?",
                        (entry["id"],),
                    ).fetchone()
                    return _row_to_entry(updated)

                cur = conn.execute(
                    """
                    INSERT INTO autofill_entries (
                        field_key, label, value, aliases, profile, domain_hints,
                        use_count, last_used_at, source, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?)
                    """,
                    (
                        norm_key,
                        clean_label,
                        clean_val,
                        json.dumps(clean_aliases, ensure_ascii=False),
                        clean_profile,
                        json.dumps(clean_domains, ensure_ascii=False),
                        str(source or "manual"),
                        now,
                        now,
                    ),
                )
                conn.commit()
                inserted = conn.execute(
                    "SELECT * FROM autofill_entries WHERE id = ?",
                    (int(cur.lastrowid),),
                ).fetchone()
                return _row_to_entry(inserted)
            finally:
                conn.close()

    def list_entries(self, *, profile: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if profile and profile.strip():
                    rows = conn.execute(
                        """
                        SELECT * FROM autofill_entries
                        WHERE profile = ?
                        ORDER BY use_count DESC, updated_at DESC, id ASC
                        """,
                        (profile.strip().lower(),),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM autofill_entries
                        ORDER BY use_count DESC, updated_at DESC, id ASC
                        """
                    ).fetchall()
                return [_row_to_entry(r) for r in rows]
            finally:
                conn.close()

    def delete_entry(self, entry_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM autofill_entries WHERE id = ?", (int(entry_id),))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def delete_by_key(self, field_key: str, *, profile: str | None = None) -> int:
        norm_key = _normalize_key(field_key)
        if not norm_key:
            return 0
        with self._lock:
            conn = self._connect()
            try:
                if profile and profile.strip():
                    cur = conn.execute(
                        "DELETE FROM autofill_entries WHERE field_key = ? AND profile = ?",
                        (norm_key, profile.strip().lower()),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM autofill_entries WHERE field_key = ?",
                        (norm_key,),
                    )
                conn.commit()
                return int(cur.rowcount)
            finally:
                conn.close()

    def record_use(
        self,
        entry_id: int,
        *,
        domain_hint: str = "",
        is_private: bool = False,
    ) -> bool:
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM autofill_entries WHERE id = ?",
                    (int(entry_id),),
                ).fetchone()
                if row is None:
                    return False
                entry = _row_to_entry(row)
                hints = list(entry["domain_hints"])
                if domain_hint and not is_private:
                    hints = _merge_domain_hints_lru(hints, [domain_hint])
                conn.execute(
                    """
                    UPDATE autofill_entries
                    SET use_count = use_count + 1,
                        last_used_at = ?,
                        domain_hints = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now, json.dumps(hints, ensure_ascii=False), now, int(entry_id)),
                )
                conn.commit()
                return True
            finally:
                conn.close()

    def dismiss_candidate(self, field_key: str, value: str) -> None:
        norm_key = _normalize_key(field_key)
        clean_val = str(value or "").strip()
        if not norm_key or not clean_val:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO autofill_dismissals (field_key, value_hash, dismissed_at)
                    VALUES (?, ?, ?)
                    """,
                    (norm_key, _hash_value(clean_val), _utc_now_iso()),
                )
                conn.commit()
            finally:
                conn.close()

    def is_dismissed(self, field_key: str, value: str) -> bool:
        norm_key = _normalize_key(field_key)
        clean_val = str(value or "").strip()
        if not norm_key or not clean_val:
            return False
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT 1 FROM autofill_dismissals WHERE field_key = ? AND value_hash = ?",
                    (norm_key, _hash_value(clean_val)),
                ).fetchone()
                return row is not None
            finally:
                conn.close()

    def clear_dismissals(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM autofill_dismissals")
                conn.commit()
                return int(cur.rowcount)
            finally:
                conn.close()

    def _has_stored_value(self, field_key: str, value: str) -> bool:
        norm_key = _normalize_key(field_key)
        dedupe_val = _normalize_value_for_dedupe(value)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT value FROM autofill_entries WHERE field_key = ?",
                    (norm_key,),
                ).fetchall()
                return any(_normalize_value_for_dedupe(r["value"]) == dedupe_val for r in rows)
            finally:
                conn.close()

    def match_field(
        self,
        field_ctx: dict[str, Any],
        *,
        limit: int = 3,
        min_score: float = DEFAULT_MATCH_MIN_SCORE,
    ) -> list[dict[str, Any]]:
        if is_sensitive_field(field_ctx):
            return []
        meta = _combined_field_metadata(field_ctx)
        if not meta:
            return []

        canonical = resolve_canonical_field_key(field_ctx)
        meta_expanded = _expand_identifier_tokens(meta)
        is_non_profile = bool(
            _NON_PROFILE_FIELD_RE.search(meta) or _NON_PROFILE_FIELD_RE.search(meta_expanded)
        )
        host = extract_url_host(str(field_ctx.get("url") or ""))
        bundle_id = str(field_ctx.get("bundle_id") or "").strip().lower()
        meta_lower = meta.lower()
        query_tokens = set(_extract_search_tokens(meta_expanded))

        candidates: dict[int, tuple[dict[str, Any], float]] = {}

        with self._lock:
            conn = self._connect()
            try:
                if canonical and not is_non_profile:
                    for row in conn.execute(
                        "SELECT * FROM autofill_entries WHERE field_key = ?",
                        (canonical,),
                    ).fetchall():
                        entry = _row_to_entry(row)
                        candidates[entry["id"]] = (entry, 0.78)

                fts_q = _fts_query_safe(meta)
                if fts_q:
                    try:
                        fts_rows = conn.execute(
                            """
                            SELECT e.*, bm25(autofill_entries_fts, 3.0, 3.0, 2.5, 1.0, 0.2) AS rank
                            FROM autofill_entries_fts f
                            JOIN autofill_entries e ON e.id = f.rowid
                            WHERE autofill_entries_fts MATCH ?
                            ORDER BY rank ASC
                            LIMIT 12
                            """,
                            (fts_q,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        fts_rows = []
                    for row in fts_rows:
                        entry = _row_to_entry(row)
                        if is_sensitive_value(entry["value"]):
                            continue
                        is_canonical_entry = entry["field_key"] in CANONICAL_LABELS
                        if is_non_profile and is_canonical_entry:
                            continue
                        label_tokens = set(
                            _extract_search_tokens(
                                f"{entry['field_key']} {entry['label']} {' '.join(entry['aliases'])}"
                            )
                        )
                        overlap = len(query_tokens & label_tokens)
                        if overlap == 0 and canonical != entry["field_key"]:
                            continue
                        denom = max(1, max(len(query_tokens), min(len(label_tokens), 4)))
                        coverage = overlap / denom
                        base = 0.35 + 0.40 * min(1.0, coverage)
                        # Exact label or alias match bonus (skipped for generic single-word canonical labels inside unrelated phrases)
                        entry_label_low = entry["label"].strip().lower()
                        exact_alias_hit = any(
                            a.strip().lower() in meta_lower
                            for a in entry["aliases"]
                            if len(a.strip()) >= 3
                        )
                        exact_label_hit = bool(
                            entry_label_low
                            and (
                                entry_label_low == meta_lower
                                or (
                                    not is_non_profile
                                    and len(entry_label_low) >= 4
                                    and entry_label_low in meta_lower
                                    and (not is_canonical_entry or len(query_tokens) <= 3)
                                )
                            )
                        )
                        if exact_label_hit or exact_alias_hit:
                            base = max(base, 0.75)
                        prev = candidates.get(entry["id"])
                        if prev is None or base > prev[1]:
                            candidates[entry["id"]] = (entry, base)
            finally:
                conn.close()

        scored: list[dict[str, Any]] = []
        seen_values: set[str] = set()
        ranked_items: list[tuple[float, dict[str, Any]]] = []
        for entry, base_score in candidates.values():
            if is_sensitive_value(entry["value"]):
                continue
            score = base_score
            # Domain or native app bundle hint boost
            if host and any(
                host == h or host.endswith("." + h) or h.endswith("." + host)
                for h in entry["domain_hints"]
            ):
                score += 0.15
            elif bundle_id and bundle_id in entry["domain_hints"]:
                score += 0.12
            # Small use-frequency tie-breaker (up to +0.05)
            score += min(0.05, 0.015 * math.log1p(max(0, entry["use_count"])))
            if score >= min_score:
                ranked_items.append((score, entry))

        ranked_items.sort(
            key=lambda item: (-item[0], -item[1]["use_count"], item[1]["id"])
        )
        for score, entry in ranked_items:
            dedupe = _normalize_value_for_dedupe(entry["value"])
            if dedupe in seen_values:
                continue
            seen_values.add(dedupe)
            scored.append(
                {
                    "id": entry["id"],
                    "field_key": entry["field_key"],
                    "label": entry["label"],
                    "value": entry["value"],
                    "profile": entry["profile"],
                    "score": round(min(1.0, score), 3),
                }
            )
            if len(scored) >= max(1, limit):
                break
        return scored

    def evaluate_blur_learning(
        self,
        field_ctx: dict[str, Any],
        typed_value: str,
        *,
        session_suppressed: set[tuple[str, str]] | None = None,
    ) -> dict[str, Any] | None:
        if bool(field_ctx.get("is_multiline")):
            return None
        if is_sensitive_field(field_ctx):
            return None
        clean_val = str(typed_value or "").strip()
        if not (3 <= len(clean_val) <= 180):
            return None
        if "\n" in clean_val or "\r" in clean_val:
            return None
        if is_sensitive_value(clean_val):
            return None

        canonical = resolve_canonical_field_key(field_ctx)
        if not canonical:
            return None

        if self._has_stored_value(canonical, clean_val):
            return None
        if self.is_dismissed(canonical, clean_val):
            return None
        if session_suppressed is not None:
            if (canonical, _normalize_value_for_dedupe(clean_val)) in session_suppressed:
                return None

        host = extract_url_host(str(field_ctx.get("url") or ""))
        domain_hint = host or str(field_ctx.get("bundle_id") or "").strip().lower()
        return {
            "field_key": canonical,
            "label": CANONICAL_LABELS.get(canonical, canonical.replace("_", " ").title()),
            "value": clean_val,
            "profile": "personal",
            "domain_hint": domain_hint,
            "app": str(field_ctx.get("app") or ""),
            "bundle_id": str(field_ctx.get("bundle_id") or ""),
        }

    def sync_fact_to_autofill(
        self,
        summary: str,
        detail: str = "",
        *,
        source: str = "memory",
    ) -> list[dict[str, Any]]:
        """Extract unambiguous canonical profile details (URLs, email, canonical detail) into autofill_entries."""
        candidates = extract_profile_autofill_candidates(summary, detail)
        saved: list[dict[str, Any]] = []
        for field_key, val in candidates:
            if self._has_stored_value(field_key, val):
                continue
            try:
                entry = self.add_or_update(
                    field_key,
                    val,
                    profile="personal",
                    source=source,
                )
                saved.append(entry)
            except ValueError:
                continue
        return saved

    def sync_from_memories(self) -> int:
        """Backfill canonical profile details already saved in the memories table into autofill_entries."""
        rows: list[tuple[str, str]] = []
        with self._lock:
            conn = self._connect()
            try:
                has_mem = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'"
                ).fetchone()
                if has_mem is None:
                    return 0
                fetched = conn.execute(
                    "SELECT summary, detail FROM memories WHERE status = 'active' ORDER BY id ASC"
                ).fetchall()
                rows = [(str(r["summary"] or ""), str(r["detail"] or "")) for r in fetched]
            finally:
                conn.close()

        count = 0
        for summary, detail in rows:
            count += len(self.sync_fact_to_autofill(summary, detail, source="memory"))
        return count


_LINKEDIN_URL_RE = re.compile(r"https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9._\-/%]+", re.IGNORECASE)
_GITHUB_URL_RE = re.compile(r"https?://(?:www\.)?github\.com/[A-Za-z0-9._\-]+/?", re.IGNORECASE)
_TWITTER_URL_RE = re.compile(r"https?://(?:www\.)?(?:x\.com|twitter\.com)/[A-Za-z0-9_]+/?", re.IGNORECASE)
_EMAIL_VALUE_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")


def extract_profile_autofill_candidates(summary: str, detail: str = "") -> list[tuple[str, str]]:
    """Extract safe, unambiguous canonical autofill (field_key, value) pairs from a memory fact."""
    sum_clean = str(summary or "").strip()
    det_clean = str(detail or "").strip()
    combined = f"{sum_clean} {det_clean}".strip()
    if not combined:
        return []
    if is_sensitive_field({"label": sum_clean}):
        return []

    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(key: str, raw_val: str) -> None:
        val = raw_val.strip().rstrip(".,;)")
        if not val or is_sensitive_value(val):
            return
        sig = (key, _normalize_value_for_dedupe(val))
        if sig not in seen:
            seen.add(sig)
            found.append((key, val))

    for m in _LINKEDIN_URL_RE.findall(combined):
        _add("linkedin_url", m)
    for m in _GITHUB_URL_RE.findall(combined):
        _add("github_url", m)
    for m in _TWITTER_URL_RE.findall(combined):
        _add("twitter_url", m)
    for m in _EMAIL_VALUE_RE.findall(combined):
        _add("email", m)

    # If the memory summary names a canonical profile key and detail holds the clean value, sync it too.
    canonical = resolve_canonical_field_key({"label": sum_clean})
    if (
        canonical
        and det_clean
        and 3 <= len(det_clean) <= 180
        and "\n" not in det_clean
        and not is_sensitive_value(det_clean)
    ):
        _add(canonical, det_clean)

    return found


_SMART_AUTOFILL_SYSTEM_PROMPT = (
    "You are Tori's macOS Smart Autofill engine. Given target form fields, the user's saved "
    "autofill profile entries, and concise personal memory, return ONLY accurate, concise values "
    "to fill the requested fields. Never invent facts you do not know, never output secrets, "
    "passwords, OTPs, payment cards, or placeholders. Reply strictly as JSON: "
    '{"fills": [{"field_index": 0, "label": "...", "value": "...", "confidence": 0.9}]}. '
    "Omit any field you cannot fill reliably."
)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _field_display_label(field_ctx: dict[str, Any], fallback_idx: int) -> str:
    for key in ("linked_label", "placeholder", "title", "description", "dom_id", "label"):
        val = str(field_ctx.get(key) or "").strip()
        if val:
            return val[:60]
    return f"Field {fallback_idx + 1}"


def run_smart_autofill(
    store: AutofillStore,
    field_ctx: dict[str, Any],
    *,
    router: Any | None = None,
    memory_store: Any | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    request_id = str(field_ctx.get("request_id") or "")
    if cancel_event is not None and cancel_event.is_set():
        return {"request_id": request_id, "fills": [], "mode": "none", "notice": ""}
    if is_sensitive_field(field_ctx):
        return {
            "request_id": request_id,
            "fills": [],
            "mode": "none",
            "notice": "Skipped sensitive field",
        }

    app_name = str(field_ctx.get("app") or "")
    bundle_id = str(field_ctx.get("bundle_id") or "")
    window_title = str(field_ctx.get("window_title") or "")
    url_host = extract_url_host(str(field_ctx.get("url") or ""))

    # Build indexed candidate list: 0 = focused field, 1..N = empty surrounding fields.
    indexed_fields: list[tuple[int, dict[str, Any]]] = [(0, dict(field_ctx))]
    raw_surrounding = field_ctx.get("surrounding_fields")
    if isinstance(raw_surrounding, list):
        for pos, item in enumerate(raw_surrounding[:12], start=1):
            if not isinstance(item, dict):
                continue
            f_idx = int(item.get("field_index", pos))
            if f_idx == 0:
                continue
            merged = dict(item)
            merged.setdefault("app", app_name)
            merged.setdefault("bundle_id", bundle_id)
            merged.setdefault("window_title", window_title)
            merged.setdefault("url", field_ctx.get("url") or "")
            if is_sensitive_field(merged):
                continue
            indexed_fields.append((f_idx, merged))

    fills_by_index: dict[int, dict[str, Any]] = {}
    unmatched: list[tuple[int, dict[str, Any]]] = []

    # Phase 1: Instant local deterministic pass across all eligible fields.
    for f_idx, f_ctx in indexed_fields:
        if is_sensitive_field(f_ctx):
            continue
        matches = store.match_field(f_ctx, limit=1, min_score=0.58)
        if matches:
            top = matches[0]
            fills_by_index[f_idx] = {
                "field_index": f_idx,
                "label": str(top["label"]),
                "value": str(top["value"]),
                "source": "local",
                "confidence": float(top["score"]),
                "entry_id": int(top["id"]),
                "profile": str(top["profile"]),
            }
        else:
            unmatched.append((f_idx, f_ctx))

    # Phase 2: LLM fill for remaining unmatched/open-ended fields when configured.
    backend_name = str(getattr(router, "backend_name", "rules") or "rules")
    if (
        unmatched
        and router is not None
        and backend_name != "rules"
        and (cancel_event is None or not cancel_event.is_set())
    ):
        allowed_indices = {f_idx for f_idx, _ in unmatched}
        unmatched_by_index = {f_idx: f_ctx for f_idx, f_ctx in unmatched}
        safe_fields_payload = [
            {
                "field_index": f_idx,
                "label": _field_display_label(f_ctx, f_idx),
                "placeholder": str(f_ctx.get("placeholder") or "")[:120],
                "dom_id": str(f_ctx.get("dom_id") or "")[:80],
                "is_multiline": bool(f_ctx.get("is_multiline")),
            }
            for f_idx, f_ctx in unmatched
        ]
        entries_payload = [
            {
                "key": e["field_key"],
                "label": e["label"],
                "profile": e["profile"],
                "value": e["value"],
            }
            for e in store.list_entries()[:40]
            if not is_sensitive_value(e["value"])
        ]

        memory_context = ""
        if memory_store is not None:
            query_hint = " ".join(
                f["label"] + " " + f["placeholder"] for f in safe_fields_payload
            ).strip() or window_title or app_name
            try:
                if hasattr(memory_store, "recall_context"):
                    memory_context = str(memory_store.recall_context(query_hint) or "")[:1800]
                else:
                    blocks: list[str] = []
                    if hasattr(memory_store, "get_l0_core_block"):
                        core = str(memory_store.get_l0_core_block(max_chars=900) or "").strip()
                        if core:
                            blocks.append(core)
                    elif hasattr(memory_store, "render_l0_core_block"):
                        core = str(memory_store.render_l0_core_block(max_chars=900) or "").strip()
                        if core:
                            blocks.append(core)

                    if hasattr(memory_store, "search_memory"):
                        res_mem = memory_store.search_memory(query_hint, limit=5)
                        if isinstance(res_mem, dict):
                            for hit in res_mem.get("facts") or []:
                                summary = str(hit.get("summary") or "").strip()
                                if summary and summary not in "\n".join(blocks):
                                    blocks.append(f"- {summary}")
                    elif hasattr(memory_store, "search_memories"):
                        hits = memory_store.search_memories(query_hint, limit=5)
                        for hit in hits or []:
                            summary = str(hit.get("summary") or "").strip()
                            if summary and summary not in "\n".join(blocks):
                                blocks.append(f"- {summary}")

                    if not blocks and hasattr(memory_store, "retrieve_context"):
                        ctx_str = str(memory_store.retrieve_context(query_hint) or "").strip()
                        if ctx_str:
                            blocks.append(ctx_str)

                    memory_context = "\n".join(blocks)[:1800]
            except Exception:
                memory_context = ""

        prompt_obj = {
            "app": app_name,
            "host": url_host,
            "window_title": scrub_local_secrets(window_title)[:160],
            "fields_to_fill": safe_fields_payload,
            "saved_profile": entries_payload,
            "personal_memory": scrub_local_secrets(memory_context),
        }
        try:
            raw_reply = router.generate_text(
                _SMART_AUTOFILL_SYSTEM_PROMPT,
                json.dumps(prompt_obj, ensure_ascii=False),
                json_mode=True,
                cancel_event=cancel_event,
            )
            parsed = _extract_json_object(raw_reply)
            raw_fills = parsed.get("fills")
            if isinstance(raw_fills, list):
                for item in raw_fills:
                    if not isinstance(item, dict):
                        continue
                    try:
                        f_idx = int(item.get("field_index"))
                    except (TypeError, ValueError):
                        continue
                    if f_idx not in allowed_indices or f_idx in fills_by_index:
                        continue
                    val = str(item.get("value") or "").strip()
                    if not val or is_sensitive_value(val):
                        continue
                    conf = float(item.get("confidence", 0.75) or 0.75)
                    if conf < 0.5:
                        continue
                    fills_by_index[f_idx] = {
                        "field_index": f_idx,
                        "label": str(item.get("label") or "").strip()
                        or _field_display_label(unmatched_by_index[f_idx], f_idx),
                        "value": val,
                        "source": "ai",
                        "confidence": round(min(1.0, max(0.0, conf)), 3),
                        "entry_id": None,
                        "profile": "ai",
                    }
        except Exception:
            pass

    ordered_fills = [fills_by_index[idx] for idx in sorted(fills_by_index.keys())]
    if len(ordered_fills) > 1:
        mode = "multi"
        notice = f"Ready to fill {len(ordered_fills)} fields"
    elif len(ordered_fills) == 1:
        mode = "single"
        notice = ""
    else:
        mode = "none"
        if backend_name == "rules":
            notice = "No local match — configure AI in Tori to smart-fill custom fields"
        else:
            notice = "No matching autofill info found for this field"

    return {
        "request_id": request_id,
        "fills": ordered_fills,
        "mode": mode,
        "notice": notice,
    }


_AUTOFILL_IPC_COMMANDS = frozenset(
    {
        "autofill_query",
        "autofill_record_use",
        "autofill_save",
        "autofill_delete",
        "autofill_list",
        "autofill_observe_blur",
        "autofill_dismiss",
        "autofill_mute_app",
        "autofill_unmute_app",
        "autofill_unmute_apps",
        "toggle_autofill",
        "toggle_autofill_learn_prompts",
        "autofill_ai_fill",
        "autofill_cancel_ai",
        "autofill_suppress_clipboard",
    }
)


class AutofillIPCDispatcher:
    """Low-latency IPC handler for universal autofill, bypassing clipboard poll queues."""

    def __init__(
        self,
        *,
        store: AutofillStore,
        state_dir: Path,
        ipc: Any,
        get_router: Callable[[], Any | None],
        get_memory_store: Callable[[], Any | None],
        on_status_change: Callable[[dict[str, Any]], None] | None = None,
        on_suppress_clipboard: Callable[[float], None] | None = None,
    ) -> None:
        self.store = store
        self.state_dir = Path(state_dir).expanduser()
        self.ipc = ipc
        self._get_router = get_router
        self._get_memory_store = get_memory_store
        self._on_status_change = on_status_change
        self._on_suppress_clipboard = on_suppress_clipboard
        self._session_suppressed: set[tuple[str, str]] = set()
        self._ai_lock = threading.Lock()
        self._latest_ai_request_id = ""
        self._active_ai_cancel: threading.Event | None = None

    def cancel_active_ai(self) -> None:
        with self._ai_lock:
            self._latest_ai_request_id = ""
            if self._active_ai_cancel is not None:
                self._active_ai_cancel.set()

    def _broadcast(self, event: dict[str, Any]) -> None:
        if self.ipc is not None:
            self.ipc.broadcast(event)

    def _is_app_autofill_muted(self, cfg: dict[str, Any], app_name: str, bundle_id: str) -> bool:
        muted = {str(a).strip().lower() for a in cfg.get("autofill_muted_apps", []) if str(a).strip()}
        if not muted:
            return False
        return (app_name.strip().lower() in muted) or (bundle_id.strip().lower() in muted)

    def handle_message(self, msg: dict[str, Any]) -> bool:
        cmd_type = str(msg.get("type") or "").strip()
        if cmd_type == "cancel_request":
            self.cancel_active_ai()
            return False
        if cmd_type == "autofill_cancel_ai":
            self.cancel_active_ai()
            return True
        if cmd_type == "autofill_suppress_clipboard":
            try:
                dur = float(msg.get("duration_sec", 0.9) or 0.9)
            except (TypeError, ValueError):
                dur = 0.9
            if self._on_suppress_clipboard is not None:
                self._on_suppress_clipboard(dur)
            return True
        if cmd_type not in _AUTOFILL_IPC_COMMANDS:
            return False

        if cmd_type == "autofill_query":
            req_id = str(msg.get("request_id") or "")
            cfg = load_user_settings(self.state_dir)
            app_name = str(msg.get("app") or "")
            bundle_id = str(msg.get("bundle_id") or "")
            if (
                not bool(cfg.get("autofill_enabled", True))
                or bool(cfg.get("paused", False))
                or self._is_app_autofill_muted(cfg, app_name, bundle_id)
            ):
                suggestions: list[dict[str, Any]] = []
            else:
                suggestions = self.store.match_field(msg, limit=3)
            self._broadcast(
                {
                    "type": "autofill_suggestions",
                    "request_id": req_id,
                    "suggestions": suggestions,
                    "can_ai_fill": not is_sensitive_field(msg),
                    "frame": msg.get("frame") or {},
                }
            )
            return True

        if cmd_type == "autofill_record_use":
            try:
                entry_id = int(msg.get("entry_id") or 0)
            except (TypeError, ValueError):
                entry_id = 0
            if entry_id > 0:
                host = extract_url_host(str(msg.get("url") or ""))
                hint = host or str(msg.get("bundle_id") or "").strip().lower()
                win_title = str(msg.get("window_title") or "").strip().lower()
                is_priv = bool(msg.get("is_private")) or any(
                    m in win_title for m in _INCOGNITO_MARKERS
                )
                self.store.record_use(entry_id, domain_hint=hint, is_private=is_priv)
            return True

        if cmd_type == "autofill_save":
            field_key = str(msg.get("field_key") or "").strip()
            value = str(msg.get("value") or "").strip()
            label = str(msg.get("label") or "").strip()
            profile = str(msg.get("profile") or "personal").strip() or "personal"
            source = str(msg.get("source") or "manual").strip() or "manual"
            raw_aliases = msg.get("aliases")
            aliases = (
                [str(a).strip() for a in raw_aliases if str(a).strip()]
                if isinstance(raw_aliases, list)
                else []
            )
            raw_domains = msg.get("domain_hints")
            domain_hints: list[str] = []
            if isinstance(raw_domains, list):
                domain_hints.extend(str(d).strip() for d in raw_domains if str(d).strip())
            single_hint = str(msg.get("domain_hint") or "").strip()
            if single_hint:
                domain_hints.append(single_hint)
            error_msg = ""
            try:
                self.store.add_or_update(
                    field_key,
                    value,
                    label=label,
                    aliases=aliases,
                    profile=profile,
                    domain_hints=domain_hints,
                    source=source,
                )
            except ValueError as exc:
                error_msg = str(exc)
            self._broadcast(
                {
                    "type": "autofill_entries",
                    "entries": self.store.list_entries(),
                    "error": error_msg,
                }
            )
            return True

        if cmd_type == "autofill_delete":
            try:
                entry_id = int(msg.get("id") or 0)
            except (TypeError, ValueError):
                entry_id = 0
            if entry_id > 0:
                self.store.delete_entry(entry_id)
            self._broadcast(
                {
                    "type": "autofill_entries",
                    "entries": self.store.list_entries(),
                    "error": "",
                }
            )
            return True

        if cmd_type == "autofill_list":
            self._broadcast(
                {
                    "type": "autofill_entries",
                    "entries": self.store.list_entries(),
                    "error": "",
                }
            )
            return True

        if cmd_type == "autofill_observe_blur":
            cfg = load_user_settings(self.state_dir)
            app_name = str(msg.get("app") or "")
            bundle_id = str(msg.get("bundle_id") or "")
            if (
                not bool(cfg.get("autofill_enabled", True))
                or not bool(cfg.get("autofill_learn_prompts", True))
                or bool(cfg.get("paused", False))
                or self._is_app_autofill_muted(cfg, app_name, bundle_id)
            ):
                return True
            typed_value = str(msg.get("typed_value") or "")
            candidate = self.store.evaluate_blur_learning(
                msg,
                typed_value,
                session_suppressed=self._session_suppressed,
            )
            if candidate is not None:
                self._session_suppressed.add(
                    (candidate["field_key"], _normalize_value_for_dedupe(candidate["value"]))
                )
                self._broadcast(
                    {
                        "type": "autofill_learn_prompt",
                        **candidate,
                        "frame": msg.get("frame") or {},
                    }
                )
            return True

        if cmd_type == "autofill_dismiss":
            field_key = str(msg.get("field_key") or "").strip()
            value = str(msg.get("value") or "").strip()
            if field_key and value:
                self.store.dismiss_candidate(field_key, value)
                self._session_suppressed.add(
                    (_normalize_key(field_key), _normalize_value_for_dedupe(value))
                )
            return True

        if cmd_type == "autofill_mute_app":
            app_name = str(msg.get("app") or "").strip()
            if app_name:
                updated = save_user_settings(self.state_dir, mute_autofill_app=app_name)
                if self._on_status_change is not None:
                    self._on_status_change(updated)
            return True

        if cmd_type == "autofill_unmute_app":
            app_name = str(msg.get("app") or "").strip()
            if app_name:
                updated = save_user_settings(self.state_dir, unmute_autofill_app=app_name)
                if self._on_status_change is not None:
                    self._on_status_change(updated)
            return True

        if cmd_type == "autofill_unmute_apps":
            updated = save_user_settings(self.state_dir, clear_autofill_muted_apps=True)
            if self._on_status_change is not None:
                self._on_status_change(updated)
            return True

        if cmd_type == "toggle_autofill":
            cur = load_user_settings(self.state_dir)
            updated = save_user_settings(
                self.state_dir,
                autofill_enabled=not bool(cur.get("autofill_enabled", True)),
            )
            if self._on_status_change is not None:
                self._on_status_change(updated)
            return True

        if cmd_type == "toggle_autofill_learn_prompts":
            cur = load_user_settings(self.state_dir)
            updated = save_user_settings(
                self.state_dir,
                autofill_learn_prompts=not bool(cur.get("autofill_learn_prompts", True)),
            )
            if self._on_status_change is not None:
                self._on_status_change(updated)
            return True

        if cmd_type == "autofill_ai_fill":
            req_id = str(msg.get("request_id") or "")
            cfg = load_user_settings(self.state_dir)
            app_name = str(msg.get("app") or "")
            bundle_id = str(msg.get("bundle_id") or "")
            if self._is_app_autofill_muted(cfg, app_name, bundle_id):
                self._broadcast(
                    {
                        "type": "autofill_ai_result",
                        "request_id": req_id,
                        "fills": [],
                        "mode": "none",
                        "notice": f"Autofill is muted for {app_name or 'this app'}",
                        "frame": msg.get("frame") or {},
                    }
                )
                return True

            cancel_ev = threading.Event()
            with self._ai_lock:
                if self._active_ai_cancel is not None:
                    self._active_ai_cancel.set()
                self._latest_ai_request_id = req_id
                self._active_ai_cancel = cancel_ev

            payload_copy = dict(msg)

            def _worker() -> None:
                result = run_smart_autofill(
                    self.store,
                    payload_copy,
                    router=self._get_router(),
                    memory_store=self._get_memory_store(),
                    cancel_event=cancel_ev,
                )
                with self._ai_lock:
                    if cancel_ev.is_set() or self._latest_ai_request_id != req_id:
                        return
                self._broadcast(
                    {
                        "type": "autofill_ai_result",
                        **result,
                        "frame": payload_copy.get("frame") or {},
                    }
                )

            threading.Thread(
                target=_worker,
                name="tori-autofill-ai",
                daemon=True,
            ).start()
            return True

        return False
