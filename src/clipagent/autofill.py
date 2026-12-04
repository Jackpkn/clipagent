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
from typing import Any
from urllib.parse import urlparse

from clipagent.local_memory import _extract_search_tokens, scrub_local_secrets
from clipagent.settings import default_state_dir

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
    r"(?<!pin)(?<!postal)(?<!zip)\bpin\b(?!\s*code))"
)

_NON_PROFILE_FIELD_RE = re.compile(
    r"(?i)\b(?:subject|issue|ticket|pull\s*request|pr\s*title|commit|"
    r"search|query|filter|message|comment|reply|chat|prompt|address\s*and\s*search)\b"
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
    if meta and _SENSITIVE_FIELD_RE.search(meta):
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
        host = extract_url_host(str(field_ctx.get("url") or ""))
        bundle_id = str(field_ctx.get("bundle_id") or "").strip().lower()
        meta_lower = meta.lower()
        query_tokens = set(_extract_search_tokens(meta))

        candidates: dict[int, tuple[dict[str, Any], float]] = {}

        with self._lock:
            conn = self._connect()
            try:
                if canonical:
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
                        label_tokens = set(
                            _extract_search_tokens(
                                f"{entry['field_key']} {entry['label']} {' '.join(entry['aliases'])}"
                            )
                        )
                        overlap = len(query_tokens & label_tokens)
                        if overlap == 0 and canonical != entry["field_key"]:
                            continue
                        coverage = overlap / max(1, min(len(query_tokens), len(label_tokens)))
                        base = 0.56 + 0.19 * min(1.0, coverage)
                        # Exact label or alias substring bonus
                        if entry["label"].lower() in meta_lower or any(
                            a.lower() in meta_lower for a in entry["aliases"] if len(a) >= 2
                        ):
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
