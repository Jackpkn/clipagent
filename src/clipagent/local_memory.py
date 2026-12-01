"""Fast, zero-dependency local SQLite + FTS5 progressive memory store for Tori.

Stores confirmed facts ("remember this"), learned procedural rules (closed feedback loop),
and full conversation turns (user + assistant) locally at ~/.tori/memory.db (0600) so Tori
never goes amnesic when Docker/PIME Brain is stopped, while staying <10ms per lookup and
strictly token-budgeted via progressive disclosure (tiny L0 core block + on-demand search).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Sequence

from clipagent.settings import default_state_dir

_SECRET_SCRUB_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9\s_-]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9\s_-]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z\-_]{30,}|AQ\.[A-Za-z0-9_\-]{20,})\b"),
    re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]{10,}=*"),
    re.compile(
        r"(?i)\b(api[_-]?key|secret|password|passwd|token|database_url)\s*[:=]\s*['\"]?([^\s'\",;]{6,})['\"]?"
    ),
]


def scrub_local_secrets(text: str) -> str:
    if not text:
        return ""
    out = text
    for pat in _SECRET_SCRUB_PATTERNS:
        if pat.groups == 2:
            out = pat.sub(lambda m: f"{m.group(1)}=[REDACTED]", out)
        elif pat.groups == 1:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def _extract_search_tokens(query: str) -> list[str]:
    """Extract Unicode-safe search tokens across any script (Latin, Devanagari, CJK, Arabic, etc.)."""
    raw_parts = re.split(r"[\s\.,;:!?\"'()\[\]{}<>/\\|`~@#$%^&*+=।。！？、]+", query.lower())
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        tok = part.strip("-_")
        if not tok:
            continue
        if len(tok) < 2 and ord(tok[0]) <= 127:
            continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens[:10]


def _fts_query_from_text(query: str) -> str:
    tokens = _extract_search_tokens(query)
    if not tokens:
        return ""
    # OR-join prefix terms; SQLite FTS5 unicode61 + BM25 IDF handles term weighting language-agnostically.
    return " OR ".join(f'"{t}"*' for t in tokens)


class LocalMemoryStore:
    """Thread-safe local SQLite + FTS5 memory store (semantic, procedural, episodic turns)."""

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

                    CREATE TABLE IF NOT EXISTS memories (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        plane TEXT NOT NULL DEFAULT 'semantic',
                        summary TEXT NOT NULL,
                        detail TEXT NOT NULL DEFAULT '',
                        tags TEXT NOT NULL DEFAULT '[]',
                        confidence REAL NOT NULL DEFAULT 0.95,
                        status TEXT NOT NULL DEFAULT 'active',
                        source TEXT NOT NULL DEFAULT 'explicit',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                        summary,
                        detail,
                        tags,
                        content='memories',
                        content_rowid='id'
                    );

                    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                        INSERT INTO memories_fts(rowid, summary, detail, tags)
                        VALUES (new.id, new.summary, new.detail, new.tags);
                    END;

                    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, summary, detail, tags)
                        VALUES ('delete', old.id, old.summary, old.detail, old.tags);
                    END;

                    CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, summary, detail, tags)
                        VALUES ('delete', old.id, old.summary, old.detail, old.tags);
                        INSERT INTO memories_fts(rowid, summary, detail, tags)
                        VALUES (new.id, new.summary, new.detail, new.tags);
                    END;

                    CREATE TABLE IF NOT EXISTS conversations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_text TEXT NOT NULL,
                        assistant_text TEXT NOT NULL,
                        tools_used TEXT NOT NULL DEFAULT '[]',
                        source_app TEXT NOT NULL DEFAULT 'Tori',
                        created_at TEXT NOT NULL
                    );

                    CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
                        user_text,
                        assistant_text,
                        content='conversations',
                        content_rowid='id'
                    );

                    CREATE TRIGGER IF NOT EXISTS conversations_ai AFTER INSERT ON conversations BEGIN
                        INSERT INTO conversations_fts(rowid, user_text, assistant_text)
                        VALUES (new.id, new.user_text, new.assistant_text);
                    END;

                    CREATE TRIGGER IF NOT EXISTS conversations_ad AFTER DELETE ON conversations BEGIN
                        INSERT INTO conversations_fts(conversations_fts, rowid, user_text, assistant_text)
                        VALUES ('delete', old.id, old.user_text, old.assistant_text);
                    END;

                    CREATE TABLE IF NOT EXISTS feedback_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        correction TEXT NOT NULL,
                        learned_rule TEXT NOT NULL,
                        context_query TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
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

    def save_memory(
        self,
        summary: str,
        *,
        detail: str = "",
        plane: str = "semantic",
        tags: Sequence[str] = (),
        confidence: float = 0.98,
        source: str = "explicit",
    ) -> dict[str, Any]:
        clean_summary = scrub_local_secrets(summary).strip()[:400]
        clean_detail = scrub_local_secrets(detail).strip()[:1600]
        if not clean_summary:
            raise ValueError("Memory summary cannot be empty")
        norm_plane = plane.strip().lower()
        if norm_plane not in {"semantic", "procedural", "profile", "learning"}:
            norm_plane = "semantic"
        if norm_plane == "learning":
            norm_plane = "procedural"
        tags_json = json.dumps([str(t).strip() for t in tags if str(t).strip()][:12])
        now = datetime.now(timezone.utc).isoformat()

        with self._lock:
            conn = self._connect()
            try:
                # Deduplicate identical active summaries case-insensitively.
                existing = conn.execute(
                    """
                    SELECT id FROM memories
                    WHERE status = 'active' AND plane = ? AND lower(summary) = lower(?)
                    LIMIT 1;
                    """,
                    (norm_plane, clean_summary),
                ).fetchone()
                if existing is not None:
                    mem_id = int(existing["id"])
                    conn.execute(
                        """
                        UPDATE memories
                        SET detail = CASE WHEN ? != '' THEN ? ELSE detail END,
                            tags = ?,
                            confidence = MAX(confidence, ?),
                            updated_at = ?
                        WHERE id = ?;
                        """,
                        (clean_detail, clean_detail, tags_json, float(confidence), now, mem_id),
                    )
                    conn.commit()
                    return {
                        "id": mem_id,
                        "status": "updated",
                        "plane": norm_plane,
                        "summary": clean_summary,
                    }

                cur = conn.execute(
                    """
                    INSERT INTO memories(plane, summary, detail, tags, confidence, status, source, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?);
                    """,
                    (norm_plane, clean_summary, clean_detail, tags_json, float(confidence), source, now, now),
                )
                conn.commit()
                return {
                    "id": int(cur.lastrowid),
                    "status": "saved",
                    "plane": norm_plane,
                    "summary": clean_summary,
                }
            finally:
                conn.close()

    def record_feedback(
        self,
        correction: str,
        *,
        learned_rule: str = "",
        context_query: str = "",
    ) -> dict[str, Any]:
        clean_corr = scrub_local_secrets(correction).strip()[:600]
        clean_rule = scrub_local_secrets(learned_rule or correction).strip()[:400]
        clean_ctx = scrub_local_secrets(context_query).strip()[:400]
        if not clean_rule:
            raise ValueError("Feedback rule cannot be empty")
        now = datetime.now(timezone.utc).isoformat()
        mem = self.save_memory(
            clean_rule,
            detail=f"User feedback: {clean_corr}" + (f" (context: {clean_ctx})" if clean_ctx else ""),
            plane="procedural",
            tags=("feedback", "learned_rule"),
            confidence=1.0,
            source="feedback_loop",
        )
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO feedback_log(correction, learned_rule, context_query, created_at)
                    VALUES (?, ?, ?, ?);
                    """,
                    (clean_corr, clean_rule, clean_ctx, now),
                )
                conn.commit()
            finally:
                conn.close()
        return {"status": "learned", "memory_id": mem["id"], "learned_rule": clean_rule}

    def record_conversation_turn(
        self,
        user_text: str,
        assistant_text: str,
        *,
        tools_used: Sequence[str] = (),
        source_app: str = "Tori",
    ) -> int:
        clean_user = scrub_local_secrets(user_text).strip()[:2000]
        clean_asst = scrub_local_secrets(assistant_text).strip()[:4000]
        if not (clean_user or clean_asst):
            return 0
        now = datetime.now(timezone.utc).isoformat()
        tools_json = json.dumps([str(t) for t in tools_used][:20])
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO conversations(user_text, assistant_text, tools_used, source_app, created_at)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (clean_user, clean_asst, tools_json, source_app[:80], now),
                )
                conn.commit()
                return int(cur.lastrowid)
            finally:
                conn.close()

    def search_memories(
        self,
        query: str = "",
        *,
        plane: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        tokens = _extract_search_tokens(query)
        fts_q = _fts_query_from_text(query)
        with self._lock:
            conn = self._connect()
            try:
                rows: list[sqlite3.Row] = []
                if fts_q:
                    sql = """
                        SELECT m.id, m.plane, m.summary, m.detail, m.tags, m.confidence, m.updated_at
                        FROM memories_fts f
                        JOIN memories m ON m.id = f.rowid
                        WHERE memories_fts MATCH ? AND m.status = 'active'
                    """
                    params: list[Any] = [fts_q]
                    if plane:
                        sql += " AND m.plane = ?"
                        params.append(plane)
                    sql += " ORDER BY bm25(memories_fts), m.updated_at DESC LIMIT ?;"
                    params.append(int(limit))
                    try:
                        rows = conn.execute(sql, tuple(params)).fetchall()
                    except sqlite3.Error:
                        rows = []

                if not rows and tokens:
                    # Substring fallback for non-space-delimited scripts (e.g. CJK, Thai) or compound words.
                    clauses = " OR ".join("(lower(summary) LIKE ? OR lower(detail) LIKE ?)" for _ in tokens[:6])
                    sql = f"""
                        SELECT id, plane, summary, detail, tags, confidence, updated_at
                        FROM memories
                        WHERE status = 'active' AND ({clauses})
                    """
                    params = []
                    for tok in tokens[:6]:
                        pat = f"%{tok}%"
                        params.extend([pat, pat])
                    if plane:
                        sql += " AND plane = ?"
                        params.append(plane)
                    sql += " ORDER BY updated_at DESC LIMIT ?;"
                    params.append(int(limit))
                    rows = conn.execute(sql, tuple(params)).fetchall()

                if not rows and not query.strip():
                    sql = """
                        SELECT id, plane, summary, detail, tags, confidence, updated_at
                        FROM memories
                        WHERE status = 'active'
                    """
                    params = []
                    if plane:
                        sql += " AND plane = ?"
                        params.append(plane)
                    sql += " ORDER BY updated_at DESC LIMIT ?;"
                    params.append(int(limit))
                    rows = conn.execute(sql, tuple(params)).fetchall()

                return [
                    {
                        "id": int(r["id"]),
                        "plane": str(r["plane"]),
                        "summary": str(r["summary"]),
                        "detail": str(r["detail"]),
                        "confidence": float(r["confidence"]),
                        "updated_at": str(r["updated_at"]),
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def search_conversations(
        self,
        query: str = "",
        *,
        hours: int | None = None,
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        since_iso = (
            (datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))).isoformat()
            if hours is not None
            else None
        )
        tokens = _extract_search_tokens(query)
        fts_q = _fts_query_from_text(query)
        with self._lock:
            conn = self._connect()
            try:
                rows: list[sqlite3.Row] = []
                if fts_q:
                    sql = """
                        SELECT c.id, c.user_text, c.assistant_text, c.tools_used, c.source_app, c.created_at
                        FROM conversations_fts f
                        JOIN conversations c ON c.id = f.rowid
                        WHERE conversations_fts MATCH ?
                    """
                    params: list[Any] = [fts_q]
                    if since_iso:
                        sql += " AND c.created_at >= ?"
                        params.append(since_iso)
                    sql += " ORDER BY bm25(conversations_fts), c.created_at DESC LIMIT ?;"
                    params.append(int(limit))
                    try:
                        rows = conn.execute(sql, tuple(params)).fetchall()
                    except sqlite3.Error:
                        rows = []

                if not rows and tokens:
                    clauses = " OR ".join("(lower(user_text) LIKE ? OR lower(assistant_text) LIKE ?)" for _ in tokens[:6])
                    sql = f"SELECT id, user_text, assistant_text, tools_used, source_app, created_at FROM conversations WHERE ({clauses})"
                    params = []
                    for tok in tokens[:6]:
                        pat = f"%{tok}%"
                        params.extend([pat, pat])
                    if since_iso:
                        sql += " AND created_at >= ?"
                        params.append(since_iso)
                    sql += " ORDER BY id DESC LIMIT ?;"
                    params.append(int(limit))
                    rows = conn.execute(sql, tuple(params)).fetchall()

                if not rows:
                    sql = "SELECT id, user_text, assistant_text, tools_used, source_app, created_at FROM conversations"
                    params = []
                    if since_iso:
                        sql += " WHERE created_at >= ?"
                        params.append(since_iso)
                    sql += " ORDER BY id DESC LIMIT ?;"
                    params.append(int(limit))
                    rows = conn.execute(sql, tuple(params)).fetchall()

                return [
                    {
                        "id": int(r["id"]),
                        "source": "tori_turn",
                        "user_text": str(r["user_text"])[:320],
                        "assistant_text": str(r["assistant_text"])[:420],
                        "tools_used": json.loads(r["tools_used"] or "[]"),
                        "source_app": str(r["source_app"]),
                        "timestamp": str(r["created_at"]),
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def forget_matching(self, query: str) -> int:
        clean = query.strip().lower()
        if not clean:
            return 0
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE memories
                    SET status = 'forgotten', updated_at = ?
                    WHERE status = 'active' AND (lower(summary) LIKE ? OR lower(detail) LIKE ?);
                    """,
                    (datetime.now(timezone.utc).isoformat(), f"%{clean}%", f"%{clean}%"),
                )
                conn.commit()
                return int(cur.rowcount or 0)
            finally:
                conn.close()

    def stats(self) -> dict[str, int]:
        with self._lock:
            conn = self._connect()
            try:
                sem = conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE status='active' AND plane IN ('semantic','profile');"
                ).fetchone()[0]
                proc = conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE status='active' AND plane='procedural';"
                ).fetchone()[0]
                conv = conn.execute("SELECT COUNT(*) FROM conversations;").fetchone()[0]
                return {"facts": int(sem), "rules": int(proc), "turns": int(conv)}
            finally:
                conn.close()

    def render_l0_core_block(self, *, max_chars: int = 1100) -> str:
        """Render a compact always-on L0 memory block (~250 tokens) for progressive disclosure."""
        with self._lock:
            conn = self._connect()
            try:
                rules = conn.execute(
                    """
                    SELECT summary FROM memories
                    WHERE status='active' AND plane='procedural'
                    ORDER BY updated_at DESC LIMIT 6;
                    """
                ).fetchall()
                facts = conn.execute(
                    """
                    SELECT summary FROM memories
                    WHERE status='active' AND plane IN ('profile', 'semantic')
                    ORDER BY updated_at DESC LIMIT 6;
                    """
                ).fetchall()
                turns_count = int(conn.execute("SELECT COUNT(*) FROM conversations;").fetchone()[0])
            finally:
                conn.close()

        lines: list[str] = []
        if rules:
            lines.append("Learned Rules & Preferences:")
            for r in rules:
                lines.append(f"- {r['summary']}")
        if facts:
            lines.append("Remembered Facts:")
            for f in facts:
                lines.append(f"- {f['summary']}")
        lines.append(
            f"Memory Index: {len(facts)} facts, {len(rules)} learned rules, {turns_count} saved past conversations, "
            "and Google Chrome browsing history are available on demand via tools."
        )

        text = "\n".join(lines).strip()
        if len(text) > max_chars:
            text = text[: max_chars - 4].rstrip() + "\n..."
        return text
