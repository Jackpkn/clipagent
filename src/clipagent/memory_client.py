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
from typing import Any
import urllib.parse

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
