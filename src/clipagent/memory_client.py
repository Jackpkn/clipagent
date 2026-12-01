"""Python standard library memory client bridge for PIME Brain service.

Zero third-party dependencies: strictly uses http.client, urllib.parse, json,
threading, time, socket, and ipaddress for high-performance, non-blocking desktop HUD integration.
"""

from __future__ import annotations

from datetime import datetime, timezone
import http.client
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any, Sequence
import urllib.parse

from clipagent.chrome_history import read_chrome_history_detailed
from clipagent.local_memory import LocalMemoryStore

logger = logging.getLogger("clipagent.memory_client")

# Negative heuristics: utility commands, conversions, syntax fixes, shell commands
_UTILITY_PATTERNS = [
    # Math expressions: e.g. "12 * 34", "100 / 4 + 2"
    re.compile(r"^[\d\s\+\-\*\/\^\%\(\)\.\=]+$"),
    # Numeric / currency / unit conversions: require quantity + target preposition
    re.compile(
        r"^(?:convert|change|transform)\s+(?:-?\d+(?:\.\d+)?|0x[0-9a-f]+|\$\d+|€\d+|£\d+|¥\d+)\b.*\b(?:to|in|into)\b",
        re.IGNORECASE,
    ),
    re.compile(r"^\d+\s*[\w\$€£¥]+\s+(?:to|in|into)\s+[\w\$€£¥]+", re.IGNORECASE),
    # Formatting and linting: e.g. "format this json", "format json", "prettify ..."
    re.compile(r"^(?:format|prettify|lint|minify|beautify|indent)\b", re.IGNORECASE),
    # Common CLI/shell commands: e.g. "git status", "ls -la", "pwd"
    re.compile(
        r"^(?:git\s+[a-z_-]+|ls(?:\s+-[a-zA-Z]+)?|pwd|cd\b|cat\b|echo\b|touch\b|mkdir\b|rm\b|cp\b|mv\b|curl\b|top\b|ps\b|kill\b|docker\s+[a-z_-]+|npm\s+[a-z_-]+|pnpm\s+[a-z_-]+|yarn\s+[a-z_-]+|cargo\s+[a-z_-]+|brew\s+[a-z_-]+)$",
        re.IGNORECASE,
    ),
    # Pure dictionary / definition / spelling queries
    re.compile(r"^(?:define|definition\s+of|meaning\s+of|spell|how\s+to\s+spell)\b", re.IGNORECASE),
    # Syntax fix
    re.compile(r"^(?:fix\s+syntax|syntax\s+fix|fix\s+indent)\b", re.IGNORECASE),
]

# Positive heuristics: planning, career, research, goals, personal queries
_MEMORY_INDICATOR_PATTERNS = [
    # Personal pronouns indicating personal context
    re.compile(r"\b(?:i|me|my|mine|we|our|ours|myself)\b", re.IGNORECASE),
    # Planning & goal tracking
    re.compile(
        r"\b(?:plan|plans|planning|goal|goals|target|targets|roadmap|milestone|deadline|timeline|agenda|priorities|priority|focus|prep|prepare|preparation|interview|interviews|career|visa|resume|cv|hiring|job|migration|strategy|okrs?)\b",
        re.IGNORECASE,
    ),
    # Memory recall & reflection
    re.compile(
        r"\b(?:remember|recall|memory|memories|context|history|discussed|decided|decision|previous|earlier|notes)\b",
        re.IGNORECASE,
    ),
    # Exploratory questions
    re.compile(
        r"\b(?:what\s+should|help\s+me|summarize\s+our|what\s+are\s+our|what\s+were\s+my|how\s+should\s+i)\b",
        re.IGNORECASE,
    ),
]

# Secret scrubbing patterns for defense-in-depth telemetry protection
_SECRET_PATTERNS = [
    re.compile(r"sk-[a-zA-Z0-9_-]{20,}"),
    re.compile(r"gh[pours][_-][a-zA-Z0-9]{20,}"),
    re.compile(r"github_pat_[a-zA-Z0-9_]{20,}"),
    # Generic KV secret assignments including database_url and db_url
    re.compile(
        r"(?i)(api[_-]?key|secret|password|token|bearer|authorization|database_url|db_url|connection_string)\s*[:=]\s*['\"]?([^\s'\",]+)['\"]?"
    ),
    # Database URIs (postgres, postgresql, mysql, mongodb(+srv), redis, etc.)
    re.compile(
        r"(?i)\b(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis|amqp|mssql|mariadb)://[^\s'\",]+"
    ),
    re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z]+ )?PRIVATE KEY-----"),
]


def _scrub_secrets(text: str) -> str:
    """Defense-in-depth scrubbing of API keys, tokens, and passwords."""
    if not text:
        return text
    scrubbed = text

    def _redact_kv(match: re.Match) -> str:
        prefix = match.group(1)
        return f"{prefix}=[REDACTED]"

    for pat in _SECRET_PATTERNS:
        if pat.groups == 2:
            scrubbed = pat.sub(_redact_kv, scrubbed)
        else:
            scrubbed = pat.sub("[REDACTED]", scrubbed)
    return scrubbed


def _scrub_value(val: Any) -> Any:
    """Recursively scrubs strings within values, preserving lists, tuples, and dicts."""
    if isinstance(val, str):
        return _scrub_secrets(val)
    elif isinstance(val, dict):
        return {k: _scrub_value(v) for k, v in val.items()}
    elif isinstance(val, list):
        return [_scrub_value(item) for item in val]
    elif isinstance(val, tuple):
        return tuple(_scrub_value(item) for item in val)
    return val


def _scrub_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Recursively scrubs secrets across nested telemetry dictionaries."""
    return _scrub_value(payload)


def _is_loopback(hostname: str) -> bool:
    """Verifies that hostname resolves strictly to a local loopback interface."""
    host = hostname.strip().lower().strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_pime_auth_token(pime_dir: Path | str | None = None) -> str | None:
    """Reads PIME auth token from ~/.pime/auth_token with brain.token fallback."""
    if pime_dir is not None:
        base_dir = Path(pime_dir).expanduser()
    else:
        env_dir = os.environ.get("PIME_DIR")
        if env_dir:
            base_dir = Path(env_dir).expanduser()
        else:
            base_dir = Path.home() / ".pime"

    candidates = [
        base_dir / "auth_token",
        base_dir / "brain.token",
    ]
    for candidate in candidates:
        if candidate.is_file():
            try:
                token = candidate.read_text(encoding="utf-8").strip()
                if token:
                    return token
            except (OSError, UnicodeDecodeError):
                continue

    env_token = os.environ.get("PIME_AUTH_TOKEN", "").strip()
    if env_token:
        return env_token

    return None


def should_inject_memory(instruction: str) -> bool:
    """Evaluates whether instruction benefits from retrieved PIME memory context.

    Returns False for quick utility/one-shot prompts (math, conversions, formatting,
    shell commands, dictionary lookups) to prevent polluting LLM context.
    Returns True for open-ended personal planning, career, research, or project queries.
    """
    clean = instruction.strip()
    if not clean:
        return False

    for pat in _UTILITY_PATTERNS:
        if pat.search(clean):
            return False

    for pat in _MEMORY_INDICATOR_PATTERNS:
        if pat.search(clean):
            return True

    return False


class MemoryClient:
    """Client bridge for PIME Brain service over HTTP with fail-closed security and stdlib only."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8420",
        pime_dir: Path | str | None = None,
        connect_timeout: float = 0.15,
        read_timeout: float = 3.0,
        local_store: LocalMemoryStore | None = None,
        local_db_path: Path | str | None = None,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Invalid URL scheme: {parsed.scheme!r}")

        host = (parsed.hostname or "").lower()
        if not _is_loopback(host):
            raise ValueError(f"Security fail-closed: base_url host must be loopback, got {host!r}")

        self._base_url = base_url.rstrip("/")
        self._scheme = parsed.scheme
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._pime_dir = Path(pime_dir).expanduser() if pime_dir else None
        self._connect_timeout = float(connect_timeout)
        self._read_timeout = float(read_timeout)
        self._auth_token = read_pime_auth_token(self._pime_dir)
        self._async_semaphore = threading.BoundedSemaphore(8)
        self._local_store: LocalMemoryStore | None = local_store
        self._local_db_path = local_db_path
        self._l0_cache: tuple[float, str] | None = None

    def _get_local_store(self) -> LocalMemoryStore | None:
        if self._local_store is not None:
            return self._local_store
        try:
            self._local_store = LocalMemoryStore(db_path=self._local_db_path)
        except Exception as exc:
            logger.debug("LocalMemoryStore unavailable: %s", exc)
            return None
        return self._local_store

    def _get_token(self) -> str | None:
        if not self._auth_token:
            self._auth_token = read_pime_auth_token(self._pime_dir)
        return self._auth_token

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        read_timeout: float | None = None,
    ) -> Any | None:
        """Executes HTTP request with two-stage socket timeout and graceful error recovery."""
        token = self._get_token()
        headers = {
            "Accept": "application/json",
            "User-Agent": "Tori-MemoryClient/1.4",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        body_bytes: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body_bytes = json.dumps(payload).encode("utf-8")
            headers["Content-Length"] = str(len(body_bytes))

        effective_read_timeout = self._read_timeout if read_timeout is None else float(read_timeout)

        conn: http.client.HTTPConnection | None = None
        try:
            if self._scheme == "https":
                conn = http.client.HTTPSConnection(
                    self._host,
                    self._port,
                    timeout=self._connect_timeout,
                )
            else:
                conn = http.client.HTTPConnection(
                    self._host,
                    self._port,
                    timeout=self._connect_timeout,
                )

            # Two-stage timeout: connect timeout then socket read timeout
            conn.connect()
            if conn.sock:
                conn.sock.settimeout(effective_read_timeout)

            conn.request(method, path, body=body_bytes, headers=headers)
            response = conn.getresponse()

            if response.status in (401, 403):
                logger.debug("MemoryClient auth error (%d) for %s", response.status, path)
                self._auth_token = None
                return None

            raw_body = response.read()
            if response.status >= 400:
                logger.debug("MemoryClient HTTP %d for %s", response.status, path)
                return None

            if not raw_body:
                return {}

            try:
                return json.loads(raw_body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                logger.debug("Failed to decode JSON from %s: %s", path, exc)
                return None

        except (TimeoutError, ConnectionError, OSError, http.client.HTTPException) as exc:
            logger.debug("MemoryClient %s %s failed: %s", method, path, exc)
            return None
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def retrieve_context(
        self,
        query: str,
        *,
        max_privacy_tier: str = "local_only",
        token_budget: int = 1200,
    ) -> str | None:
        """Deterministic hybrid memory retrieval formatted cleanly for prompt injection."""
        resp = self._request(
            "POST",
            "/v1/context/retrieve",
            payload={
                "query": query,
                "max_privacy_tier": max_privacy_tier,
                "top_k": 10,
            },
        )
        if not isinstance(resp, dict):
            return None

        lines: list[str] = []
        if l0 := resp.get("l0_brief", "").strip():
            lines.append(l0)
        if l1 := resp.get("l1_brief", "").strip():
            lines.append(l1)

        confirmed_facts = resp.get("confirmed_facts") or []
        if confirmed_facts:
            lines.append("Confirmed Facts:")
            for fact in confirmed_facts:
                lines.append(f"- {fact}")

        active_hypotheses = resp.get("active_hypotheses") or []
        if active_hypotheses:
            lines.append("Active Hypotheses:")
            for h in active_hypotheses:
                if isinstance(h, dict):
                    title = h.get("title", "")
                    goal = h.get("latent_goal", "")
                    if title and goal:
                        lines.append(f"- {title}: {goal}")
                    elif title:
                        lines.append(f"- {title}")
                    elif goal:
                        lines.append(f"- {goal}")
                else:
                    lines.append(f"- {h}")

        world_claims = resp.get("world_claims") or []
        if world_claims:
            lines.append("World Claims:")
            for c in world_claims:
                if isinstance(c, dict):
                    text = c.get("claim_text", "")
                    if text:
                        lines.append(f"- {text}")
                else:
                    lines.append(f"- {c}")

        procedural_skills = resp.get("procedural_skills") or []
        if procedural_skills:
            lines.append("Procedural Skills:")
            for s in procedural_skills:
                if isinstance(s, dict):
                    name = s.get("name") or s.get("summary") or ""
                    detail = s.get("detail") or s.get("guidance") or s.get("body") or ""
                    if name and detail:
                        lines.append(f"- {name}: {detail}")
                    elif name or detail:
                        lines.append(f"- {name or detail}")
                else:
                    lines.append(f"- {s}")

        recent_events = resp.get("recent_events") or []
        if recent_events:
            lines.append("Recent Observations:")
            for ev in recent_events:
                if isinstance(ev, dict):
                    title = ev.get("title") or ev.get("source") or ""
                    snippet = ev.get("snippet") or ev.get("content_text") or ""
                    if title and snippet and title != snippet:
                        lines.append(f"- {title}: {snippet}")
                    elif title or snippet:
                        lines.append(f"- {title or snippet}")
                else:
                    lines.append(f"- {ev}")

        if not lines:
            return None

        formatted = "\n".join(lines).strip()
        if not formatted:
            return None

        max_chars = token_budget * 4
        if len(formatted) > max_chars:
            formatted = formatted[:max_chars].rstrip() + "\n..."

        return formatted

    def poll_notifications(self, limit: int = 20) -> list[dict[str, Any]]:
        """Polls pending proactive watch notifications surfaced for HUD display."""
        path = f"/v1/notifications?status=pending&limit={int(limit)}"
        resp = self._request("GET", path)
        if isinstance(resp, list):
            return [item for item in resp if isinstance(item, dict)]
        return []

    def record_event_async(
        self,
        source: str,
        event_type: str,
        title: str,
        content_text: str,
        domain_or_app: str = "tori",
        raw_payload: dict[str, Any] | None = None,
        privacy_tier: str = "local_only",
    ) -> None:
        """Dispatches EventIn telemetry asynchronously on a daemon thread with bounded concurrency."""
        clean_title = _scrub_secrets(title)
        clean_content = _scrub_secrets(content_text)
        clean_payload = _scrub_payload(raw_payload or {})

        payload = {
            "source": source,
            "event_type": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "domain_or_app": domain_or_app,
            "title": clean_title,
            "content_text": clean_content,
            "raw_payload": clean_payload,
            "privacy_tier": privacy_tier,
        }

        if not self._async_semaphore.acquire(blocking=False):
            logger.debug("record_event_async dropped: concurrent queue saturated")
            return

        def _worker() -> None:
            try:
                self._request("POST", "/v1/events", payload=payload)
            except Exception as exc:
                logger.debug("record_event_async post error: %s", exc)
            finally:
                self._async_semaphore.release()

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

    def respond_watch_alert(
        self,
        notification_id: str,
        intent_id: str | None,
        open_loop_id: str | None,
        action: str,
    ) -> dict[str, Any] | None:
        """Applies user action feedback to proactive watch alert and acknowledges notification."""
        notif_id_esc = urllib.parse.quote(str(notification_id), safe="")

        if action == "confirm_goal":
            if intent_id is not None:
                intent_esc = urllib.parse.quote(str(intent_id), safe="")
                self._request(
                    "POST",
                    f"/v1/intents/{intent_esc}/feedback",
                    payload={"action": "confirm"},
                )
            ack = self._request(
                "POST",
                f"/v1/notifications/{notif_id_esc}/ack",
                payload={"status": "confirmed"},
            )
            if ack is None:
                return None
            return {
                "action": "confirm_goal",
                "notification_id": notification_id,
                "status": "confirmed",
                "ack": ack,
            }

        elif action == "not_relevant":
            if intent_id is not None:
                intent_esc = urllib.parse.quote(str(intent_id), safe="")
                self._request(
                    "POST",
                    f"/v1/intents/{intent_esc}/feedback",
                    payload={"action": "abandon"},
                )
            ack = self._request(
                "POST",
                f"/v1/notifications/{notif_id_esc}/ack",
                payload={"status": "dismissed"},
            )
            if ack is None:
                return None
            return {
                "action": "not_relevant",
                "notification_id": notification_id,
                "status": "dismissed",
                "ack": ack,
            }

        elif action == "snooze_30d":
            if intent_id is not None:
                intent_esc = urllib.parse.quote(str(intent_id), safe="")
                self._request(
                    "POST",
                    f"/v1/intents/{intent_esc}/feedback",
                    payload={"action": "snooze", "snooze_days": 30},
                )
            ack = self._request(
                "POST",
                f"/v1/notifications/{notif_id_esc}/ack",
                payload={"status": "snoozed"},
            )
            if ack is None:
                return None
            return {
                "action": "snooze_30d",
                "notification_id": notification_id,
                "status": "snoozed",
                "ack": ack,
            }

        elif action == "draft_plan":
            if open_loop_id is None:
                logger.debug("Cannot draft plan without open_loop_id")
                return None

            loop_esc = urllib.parse.quote(str(open_loop_id), safe="")
            draft_resp = self._request(
                "POST",
                f"/v1/open_loops/{loop_esc}/draft",
                read_timeout=max(self._read_timeout, 5.0),
            )
            if not isinstance(draft_resp, dict):
                return None

            ack = self._request(
                "POST",
                f"/v1/notifications/{notif_id_esc}/ack",
                payload={"status": "confirmed"},
            )
            if ack is None:
                return None

            draft_path = draft_resp.get("draft_path", "")
            content = draft_resp.get("content", "")
            summary = ""
            if draft_path and content:
                file_name = Path(draft_path).name
                summary = f"Action plan draft generated: [{file_name}](file://{draft_path})\n\n{content}"
            elif draft_path:
                summary = f"Action plan draft generated at {draft_path}"
            else:
                summary = "Action plan draft generated"

            return {
                "action": "draft_plan",
                "notification_id": notification_id,
                "open_loop_id": open_loop_id,
                "draft_path": draft_path,
                "content": content,
                "summary": summary,
                "status": "draft_created",
                "ack": ack,
            }

        logger.debug("Unknown watch alert action: %s", action)
        return None

    # ------------------------------------------------------------------
    # Progressive Disclosure + Online Learning + Local SQLite / Chrome
    # ------------------------------------------------------------------

    def get_l0_core_block(self, *, max_chars: int = 1100) -> str:
        """Fast (~2ms cached) compact L0 memory summary without bloating the prompt."""
        now = time.monotonic()
        if self._l0_cache is not None and (now - self._l0_cache[0]) < 10.0:
            return self._l0_cache[1]

        parts: list[str] = []
        local = self._get_local_store()
        if local is not None:
            try:
                local_l0 = local.render_l0_core_block(max_chars=max_chars)
                if local_l0:
                    parts.append(local_l0)
            except Exception:
                pass

        # Best-effort merge of PIME Brain L0 brief when daemon is online (fast timeout).
        pime_l0 = self._request_text("GET", "/v1/briefs/l0", read_timeout=0.35)
        if pime_l0 and "None confirmed yet." not in pime_l0:
            clean_pime = pime_l0.strip()
            if clean_pime and clean_pime[:120] not in "\n".join(parts):
                parts.append(clean_pime[:500])

        merged = "\n".join(parts).strip()
        if len(merged) > max_chars:
            merged = merged[: max_chars - 4].rstrip() + "\n..."
        self._l0_cache = (now, merged)
        return merged

    def _request_text(
        self,
        method: str,
        path: str,
        *,
        read_timeout: float | None = None,
    ) -> str | None:
        token = self._get_token()
        headers = {"Accept": "text/plain, text/markdown", "User-Agent": "Tori-MemoryClient/1.5"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        eff_read = self._read_timeout if read_timeout is None else float(read_timeout)
        conn: http.client.HTTPConnection | None = None
        try:
            conn = (
                http.client.HTTPSConnection(self._host, self._port, timeout=self._connect_timeout)
                if self._scheme == "https"
                else http.client.HTTPConnection(self._host, self._port, timeout=self._connect_timeout)
            )
            conn.connect()
            if conn.sock:
                conn.sock.settimeout(eff_read)
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            if resp.status >= 400:
                return None
            return resp.read().decode("utf-8", errors="replace")
        except Exception:
            return None
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def save_memory(
        self,
        summary: str,
        *,
        detail: str = "",
        plane: str = "semantic",
        tags: Sequence[str] = (),
        privacy_tier: str = "local_only",
    ) -> dict[str, Any]:
        """Immediately persist a confirmed fact or learned rule locally and sync to PIME Brain."""
        self._l0_cache = None
        local_res: dict[str, Any] = {"status": "skipped"}
        local = self._get_local_store()
        if local is not None:
            local_res = local.save_memory(
                summary,
                detail=detail,
                plane=plane,
                tags=tags,
                source="tori_explicit",
            )

        # Sync to PIME Brain asynchronously/best-effort so it enters pgvector + L0 briefs too.
        pime_resp = self._request(
            "POST",
            "/v1/memories/direct",
            payload={
                "summary": _scrub_secrets(summary),
                "detail": _scrub_secrets(detail),
                "plane": plane,
                "privacy_tier": privacy_tier,
                "source": "tori_explicit",
            },
            read_timeout=1.5,
        )
        return {
            "status": local_res.get("status", "saved"),
            "local_id": local_res.get("id"),
            "pime_synced": bool(isinstance(pime_resp, dict) and pime_resp.get("status") == "saved"),
            "plane": plane,
            "summary": local_res.get("summary", summary),
        }

    def record_feedback(
        self,
        correction: str,
        *,
        learned_rule: str = "",
        context_query: str = "",
    ) -> dict[str, Any]:
        """Closed feedback loop: persist a user correction as an active procedural rule immediately."""
        self._l0_cache = None
        rule_text = (learned_rule or correction).strip()
        local_res: dict[str, Any] = {"status": "learned", "learned_rule": rule_text}
        local = self._get_local_store()
        if local is not None:
            local_res = local.record_feedback(
                correction,
                learned_rule=rule_text,
                context_query=context_query,
            )

        pime_resp = self._request(
            "POST",
            "/v1/memories/direct",
            payload={
                "summary": _scrub_secrets(rule_text),
                "detail": _scrub_secrets(f"Correction: {correction} | Context: {context_query}".strip()),
                "plane": "procedural",
                "privacy_tier": "local_only",
                "confidence": 1.0,
                "source": "feedback_loop",
            },
            read_timeout=1.5,
        )
        return {
            "status": "learned",
            "learned_rule": rule_text,
            "memory_id": local_res.get("memory_id"),
            "pime_synced": bool(isinstance(pime_resp, dict) and pime_resp.get("status") == "saved"),
        }

    def record_conversation_turn(
        self,
        user_text: str,
        assistant_text: str,
        *,
        tools_used: Sequence[str] = (),
        source_app: str = "Tori",
    ) -> None:
        """Persist BOTH user prompt and Tori's answer locally and to PIME Brain."""
        self._l0_cache = None
        local = self._get_local_store()
        if local is not None:
            try:
                local.record_conversation_turn(
                    user_text,
                    assistant_text,
                    tools_used=tools_used,
                    source_app=source_app,
                )
            except Exception as exc:
                logger.debug("Local conversation turn save failed: %s", exc)

        combined = f"User: {user_text.strip()}\nTori: {assistant_text.strip()[:1200]}"
        self.record_event_async(
            source="tori_turn",
            event_type="conversation_turn",
            title=user_text.strip()[:120],
            content_text=combined,
            domain_or_app=source_app or "Tori",
            raw_payload={
                "user_text": user_text[:1000],
                "assistant_text": assistant_text[:1500],
                "tools_used": list(tools_used),
            },
            privacy_tier="local_only",
        )

    def search_memory(
        self,
        query: str,
        *,
        plane: str | None = None,
        limit: int = 8,
    ) -> dict[str, Any]:
        """Fast on-demand progressive memory search across local FTS5 + PIME hybrid backend."""
        facts: list[dict[str, Any]] = []
        past_chats: list[dict[str, Any]] = []
        seen_text: set[str] = set()

        local = self._get_local_store()
        if local is not None:
            for m in local.search_memories(query, plane=plane, limit=limit):
                key = m["summary"].lower()
                if key not in seen_text:
                    seen_text.add(key)
                    facts.append(m)
            if plane is None:
                past_chats.extend(local.search_conversations(query, limit=min(limit, 5)))

        # Merge PIME Brain hybrid retrieval when reachable.
        pime_resp = self._request(
            "POST",
            "/v1/context/retrieve",
            payload={"query": query, "max_privacy_tier": "local_only", "top_k": limit},
            read_timeout=1.2,
        )
        if isinstance(pime_resp, dict):
            for fact_str in pime_resp.get("confirmed_facts") or []:
                s = str(fact_str).strip()
                if s and s.lower() not in seen_text:
                    seen_text.add(s.lower())
                    facts.append({"plane": "pime_confirmed", "summary": s, "detail": ""})
            for hyp in pime_resp.get("active_hypotheses") or []:
                if isinstance(hyp, dict):
                    s = f"{hyp.get('title', '')}: {hyp.get('latent_goal', '')}".strip(": ")
                    if s and s.lower() not in seen_text:
                        seen_text.add(s.lower())
                        facts.append({"plane": "hypothesis", "summary": s, "detail": ""})

        return {
            "query": query,
            "facts": facts[:limit],
            "past_conversations": past_chats[: min(limit, 5)],
        }

    def get_recent_activity(
        self,
        *,
        source: str = "all",
        query: str = "",
        hours: int = 72,
        limit: int = 12,
        chrome_history_paths: Sequence[Path] | None = None,
    ) -> dict[str, Any]:
        """Fetch recent personal browsing history (Chrome + PIME) and/or past Tori conversations."""
        norm_src = (source or "all").strip().lower()
        browser_items: list[dict[str, Any]] = []
        browser_note = ""
        chat_items: list[dict[str, Any]] = []

        if norm_src in {"browser", "chrome", "browsing", "all"}:
            seen_urls: set[str] = set()
            # 1. PIME Brain captured browser visits/searches (from Chrome extension / collectors).
            pime_ev = self._request(
                "POST",
                "/v1/events/recent",
                payload={
                    "sources": ["browser_visit", "browser_search"],
                    "query": query,
                    "hours": hours,
                    "limit": limit,
                },
                read_timeout=1.0,
            )
            if isinstance(pime_ev, dict):
                for ev in pime_ev.get("events") or []:
                    if isinstance(ev, dict):
                        key = str(ev.get("title") or ev.get("id") or "")
                        seen_urls.add(key)
                        browser_items.append(ev)

            # 2. Direct read-only local Google Chrome History SQLite snapshot (privacy-filtered).
            chrome_res = read_chrome_history_detailed(
                query=query,
                hours=hours,
                limit=limit,
                history_paths=chrome_history_paths,
            )
            for row in chrome_res.get("items") or []:
                u = row.get("url", "")
                if u not in seen_urls and row.get("title", "") not in seen_urls:
                    seen_urls.add(u)
                    browser_items.append(row)
            if not browser_items and chrome_res.get("note"):
                browser_note = str(chrome_res["note"])

            browser_items.sort(key=lambda item: str(item.get("timestamp") or ""), reverse=True)
            browser_items = browser_items[:limit]

        if norm_src in {"chat", "conversation", "conversations", "tori", "all"}:
            local = self._get_local_store()
            if local is not None:
                chat_items.extend(local.search_conversations(query=query, hours=hours, limit=limit))

            pime_chat = self._request(
                "POST",
                "/v1/events/recent",
                payload={
                    "sources": ["tori_turn", "tori_prompt", "ai_chat"],
                    "query": query,
                    "hours": hours,
                    "limit": limit,
                },
                read_timeout=1.0,
            )
            if isinstance(pime_chat, dict):
                existing_ts = {str(c.get("timestamp", ""))[:19] for c in chat_items}
                for ev in pime_chat.get("events") or []:
                    if isinstance(ev, dict) and str(ev.get("timestamp", ""))[:19] not in existing_ts:
                        chat_items.append(ev)

            chat_items.sort(key=lambda item: str(item.get("timestamp") or ""), reverse=True)
            chat_items = chat_items[:limit]

        return {
            "source": norm_src,
            "query": query,
            "hours": hours,
            "browser_history": browser_items,
            "browser_note": browser_note,
            "past_conversations": chat_items,
        }

    def forget_memory(self, query: str) -> dict[str, Any]:
        self._l0_cache = None
        removed = 0
        local = self._get_local_store()
        if local is not None:
            removed = local.forget_matching(query)
        return {"status": "forgotten", "local_removed": removed, "query": query}
