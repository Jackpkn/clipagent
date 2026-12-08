"""Native multi-step tool-calling agent loop for Tori over Vertex AI Express & ADC.

Follows a 2026 progressive-disclosure agent architecture:
- Tiny always-on L0 Core Memory block (~250 tokens) in system instruction (never context-stuffed).
- First-class native Gemini/Vertex functionDeclarations:
    * Files: list_files, read_file, write_file, edit_file
    * Memory & History: memory_search, browse_history, past_conversations, memory_save, memory_feedback
    * System & Web: run_command, web_search, desktop_action
- Preserves Gemini 3/4 `thoughtSignature` parts verbatim across multi-turn functionCall rounds.
- Closed learning loop: persists full conversation turns + immediate online memory/feedback updates.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from clipagent.actions import ActionExecutor, is_unsafe_shell_command, requires_shell_confirmation
from clipagent.andi_search import (
    AndiAPIError,
    AndiSearchClient,
    merge_search_and_news_results,
)
from clipagent.autofill import AutofillStore
from clipagent.file_tools import tool_edit_file, tool_find_files, tool_list_files, tool_read_file, tool_write_file
from clipagent.integrations import build_apple_note_script, build_imessage_url
from clipagent.memory_client import MemoryClient
from clipagent.models import ActionResult, IntentType, RouteDecision
from clipagent.router import DEFAULT_GEMINI_MODEL, DEFAULT_VERTEX_LOCATION, DEFAULT_VERTEX_PROJECT, RequestCancelledError, StreamPreviewCallback, has_vertex_adc_file

AGENT_SYSTEM_PROMPT = """You are Tori, an autonomous local macOS personal AI agent with real tools on the user's computer.

CRITICAL CAPABILITIES & RULES:
1. You DO have real access to the user's local files, Google Chrome browsing history (privacy-filtered), past Tori conversations, and persistent personal memory through your tools. NEVER claim "As an AI, I do not have access to your personal browsing history or past interactions." Instead, call `browse_history`, `past_conversations`, or `memory_search` to check!
2. Files, Spotlight & Cursor Context:
   - When `[Cursor Point-and-Ask Context]` or a cursor crop image is provided, treat what the user is pointing at as the direct subject of deictic requests ("his LinkedIn", "explain this", "reply to this").
   - Use `find_files` (macOS Spotlight) to locate any PDF, document, or file across the Mac instantly. Use `list_files`, `read_file`, `write_file`, or `edit_file` to inspect or modify files, reporting exact paths.
3. Live Learning, Universal Autofill & Feedback Loop (Memory-as-a-Tool):
   - Tori HAS built-in native macOS Universal Autofill across Safari, Chrome, Dia, Arc, Brave, and Mac apps (an instant floating pill appears below empty recognized fields so the user can press `Tab` to insert; `⌥A` triggers Smart Autofill on any form or open-ended box; menu bar → **Autofill Profile…** manages entries). NEVER claim "I don't have the ability to control or integrate with autofill."
   - Whenever the user asks to add, view, check, or remove autofill details — or shares reusable personal/profile info (full name, email, phone, LinkedIn, GitHub, X/Twitter, website, address, company, job title, bio) — IMMEDIATELY call `autofill_save` (or `autofill_list` / `autofill_delete`) so it works instantly in the live autofill pill.
   - Whenever the user says "remember...", "I have this...", "note that...", or shares a durable personal/project fact, IMMEDIATELY call `memory_save` before finishing your reply.
   - Whenever the user corrects your behavior, points out a mistake, or states a standing preference/rule (e.g. "always use Vertex Express key", "keep answers concise"), IMMEDIATELY call `memory_feedback` so the learned rule is permanently stored in L0 Core Memory.
4. Progressive Disclosure (Fast & Lean Context):
   - Only your compact L0 Core Memory block is pre-loaded. Call `memory_search`, `browse_history`, or `past_conversations` on demand when prior context is relevant.
   - Keep tool calls minimal and targeted. If a tool returns empty results, be transparent about what was checked (e.g., "Checked Chrome history for the last 72h and found no matching visits") instead of giving a generic AI disclaimer.
5. Safe Execution:
   - Use `write_file` / `edit_file` for files instead of shell redirections.
   - Use `run_command` for inspecting system state or running scripts.
   - Use `desktop_action` for Apple Reminders (`todo_task`), Calendar (`calendar_event`), Gmail drafts (`gmail_compose`), Apple Notes (`apple_note`), Messages drafts (`message_draft`), or clipboard copy (`chat_reply`).
   - Use `web_search` when live external/financial/current web facts are needed. Formulate clean, unambiguous search queries yourself (handle any language, script, dialect, or typos natively, and pass `country` only when region-specific).
6. Multilingual & Final Response: Understand any language or script naturally and reply in the user's language (unless they ask otherwise). Give a clear, concise, well-structured Markdown answer directly grounded in tool outputs."""


TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "memory_search",
        "description": "Search persistent personal memory (remembered facts, learned rules, and past conversations). Fast and token-efficient.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Search keywords or topic."},
                "plane": {"type": "STRING", "description": "Optional filter: semantic, procedural, or empty for all."},
                "limit": {"type": "INTEGER", "description": "Max items (default 6)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "browse_history",
        "description": "Read the user's privacy-filtered Google Chrome browsing history and searches on this Mac.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Optional topic/domain filter; leave empty for latest browsing history."},
                "hours": {"type": "INTEGER", "description": "Lookback window in hours (default 72)."},
                "limit": {"type": "INTEGER", "description": "Max entries to return (default 12)."},
            },
        },
    },
    {
        "name": "past_conversations",
        "description": "Retrieve past conversations between the user and Tori across sessions and restarts.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Optional keyword filter; leave empty for most recent conversations."},
                "hours": {"type": "INTEGER", "description": "Lookback window in hours (default 168)."},
                "limit": {"type": "INTEGER", "description": "Max conversation turns (default 8)."},
            },
        },
    },
    {
        "name": "memory_save",
        "description": "Immediately save a confirmed fact, user detail, project note, or explicit 'remember this' item to long-term memory.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "fact": {"type": "STRING", "description": "Concise single-sentence fact to remember."},
                "detail": {"type": "STRING", "description": "Optional extra context or details."},
                "category": {"type": "STRING", "description": "One of: semantic, profile, procedural (default semantic)."},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "memory_feedback",
        "description": "Record a user correction or workflow preference as a permanent learned rule in L0 Core Memory.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "correction": {"type": "STRING", "description": "What the user corrected or asked to change."},
                "learned_rule": {"type": "STRING", "description": "Actionable concise rule Tori must follow going forward."},
            },
            "required": ["correction", "learned_rule"],
        },
    },
    {
        "name": "autofill_save",
        "description": "Save or update an entry in Tori's native macOS Universal Autofill vault so it immediately suggests and fills across Safari, Chrome, Dia, Arc, and Mac apps.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "field_key": {
                    "type": "STRING",
                    "description": "Canonical key (email, full_name, first_name, last_name, phone, linkedin_url, github_url, twitter_url, website, organization, job_title, street_address, city, state, postal_code, country, username, bio) or custom slug.",
                },
                "value": {"type": "STRING", "description": "Non-secret value to autofill."},
                "label": {"type": "STRING", "description": "Optional display label (e.g. 'LinkedIn', 'Work Email')."},
                "profile": {"type": "STRING", "description": "Profile name: 'personal' (default) or 'work'."},
                "aliases": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "Optional extra field labels or synonyms.",
                },
            },
            "required": ["field_key", "value"],
        },
    },
    {
        "name": "autofill_list",
        "description": "List all saved entries currently active in Tori's native macOS Universal Autofill vault.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "profile": {"type": "STRING", "description": "Optional profile filter ('personal', 'work', or empty for all)."},
            },
        },
    },
    {
        "name": "autofill_delete",
        "description": "Delete a saved entry from Tori's Universal Autofill vault by numeric ID or field_key.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target": {"type": "STRING", "description": "Numeric entry ID or field_key to remove."},
                "profile": {"type": "STRING", "description": "Optional profile filter when deleting by field_key."},
            },
            "required": ["target"],
        },
    },
    {
        "name": "find_files",
        "description": "Instantly locate files, PDFs, or documents anywhere on the Mac by name or content using macOS Spotlight (`mdfind`).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Filename or content keywords to search for."},
                "directory": {"type": "STRING", "description": "Optional directory scope (default: workspace, Documents, Downloads, Desktop)."},
                "limit": {"type": "INTEGER", "description": "Max files to return (default 12)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_files",
        "description": "List files and folders inside a local directory (excludes secrets and build noise).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "directory": {"type": "STRING", "description": "Directory path (supports ~ and relative paths; default current directory)."},
                "pattern": {"type": "STRING", "description": "Optional filename substring filter."},
                "limit": {"type": "INTEGER", "description": "Max entries (default 40)."},
            },
        },
    },
    {
        "name": "read_file",
        "description": "Read a line range from a local text/code/markdown file.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "File path (absolute, ~, or relative)."},
                "start_line": {"type": "INTEGER", "description": "1-based start line (default 1)."},
                "end_line": {"type": "INTEGER", "description": "1-based end line inclusive (default 200)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create a new local file or overwrite/append an existing file safely (creates parent folders and backup).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Target file path (absolute, ~, or relative)."},
                "content": {"type": "STRING", "description": "Full text content to write."},
                "overwrite": {"type": "BOOLEAN", "description": "Whether to overwrite if file exists (default true)."},
                "append": {"type": "BOOLEAN", "description": "Append to end of file instead of replacing (default false)."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace an exact text block inside an existing local file safely (with automatic backup).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Target file path."},
                "target_text": {"type": "STRING", "description": "Exact existing text to replace."},
                "replacement": {"type": "STRING", "description": "New replacement text."},
            },
            "required": ["path", "target_text", "replacement"],
        },
    },
    {
        "name": "run_command",
        "description": "Run a macOS zsh command when file/memory tools aren't enough (read-only commands run immediately; destructive commands are blocked).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {"type": "STRING", "description": "macOS zsh command string."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "web_search",
        "description": "Search the live web for real-time news, financial data, docs, or current facts in any language.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Clean search query formulated by you in the most effective language/terms."},
                "country": {"type": "STRING", "description": "Optional ISO 3166-1 country code (e.g. IN, US, JP) only if region-specific."},
                "date_range": {"type": "STRING", "description": "Optional recency filter: 24h, 7d, 30d, 90d, 1y."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "desktop_action",
        "description": "Perform a macOS desktop action: Apple Reminder (todo_task), Calendar event (calendar_event), Gmail draft (gmail_compose), Apple Note (apple_note), Messages draft (message_draft), or clipboard copy (chat_reply).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action_type": {"type": "STRING", "description": "One of: todo_task, calendar_event, gmail_compose, apple_note, message_draft, chat_reply."},
                "title": {"type": "STRING", "description": "Reminder/event title or email subject."},
                "body": {"type": "STRING", "description": "Details, email body, or text to copy."},
                "due_date": {"type": "STRING", "description": "Optional date/time phrase (e.g. 'tomorrow 5pm')."},
                "recipient": {"type": "STRING", "description": "Optional recipient email for gmail_compose."},
                "attachment_path": {"type": "STRING", "description": "Optional local file path to reveal/attach."},
            },
            "required": ["action_type"],
        },
    },
]

_TOOL_THINKING_LABELS: dict[str, str] = {
    "memory_search": "Searching personal memory…",
    "browse_history": "Checking Chrome browsing history…",
    "past_conversations": "Reading past conversations…",
    "memory_save": "Saving to memory…",
    "memory_feedback": "Learning from your feedback…",
    "find_files": "Searching Mac files…",
    "list_files": "Listing files…",
    "read_file": "Reading file…",
    "write_file": "Writing file…",
    "edit_file": "Editing file…",
    "run_command": "Running command…",
    "web_search": "Searching the web…",
    "desktop_action": "Running desktop action…",
}


@dataclass
class AgentTurnResult:
    answer_text: str
    title: str = "Tori"
    tools_used: list[str] = field(default_factory=list)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    pending_command: RouteDecision | None = None
    pending_action: ActionResult | None = None
    desktop_decision: RouteDecision | None = None
    desktop_action: ActionResult | None = None


class ToriAgentLoop:
    """Multi-step native Vertex AI function-calling agent loop (Express API key + ADC)."""

    def __init__(
        self,
        *,
        memory_client: MemoryClient,
        executor: ActionExecutor,
        backend_name: str = "vertex",
        model: str | None = None,
        api_key: str | None = None,
        project: str | None = None,
        location: str | None = None,
        thinking_level: str = "LOW",
        timeout: float = 28.0,
        max_steps: int = 6,
        workspace_dir: Path | None = None,
        state_dir: Path | None = None,
        transport: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._memory = memory_client
        self._executor = executor
        self._backend_name = (backend_name or "vertex").strip().lower()
        self._model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        self._fallback_model = "gemini-2.5-flash" if self._model == DEFAULT_GEMINI_MODEL else ""
        self._api_key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
        self._project = project or os.environ.get("GOOGLE_CLOUD_PROJECT") or DEFAULT_VERTEX_PROJECT
        self._location = location or os.environ.get("GOOGLE_CLOUD_LOCATION") or DEFAULT_VERTEX_LOCATION
        self._thinking_level = thinking_level
        self._timeout = float(timeout)
        self._max_steps = max(1, int(max_steps))
        self._workspace_dir = workspace_dir or Path.cwd()
        self._state_dir = state_dir
        local_store_obj = getattr(memory_client, "_local_store", None)
        autofill_db = (
            (state_dir / "memory.db")
            if state_dir is not None
            else (
                getattr(local_store_obj, "db_path", None)
                or getattr(memory_client, "_local_db_path", None)
            )
        )
        self._autofill = AutofillStore(db_path=autofill_db)
        self._transport = transport
        self._cached_token: str = ""
        self._token_expires_at: float = 0.0

    def _get_adc_access_token(self) -> str:
        now = time.time()
        if self._cached_token and now < self._token_expires_at:
            return self._cached_token
        adc_file = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
        if not adc_file.is_file():
            raise RuntimeError("Vertex ADC file not found")
        adc = json.loads(adc_file.read_text(encoding="utf-8"))
        form = urllib.parse.urlencode(
            {
                "client_id": adc["client_id"],
                "client_secret": adc["client_secret"],
                "refresh_token": adc["refresh_token"],
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        req = urllib.request.Request("https://oauth2.googleapis.com/token", data=form, method="POST")
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            tok = json.loads(resp.read().decode("utf-8"))
        self._cached_token = str(tok["access_token"])
        self._token_expires_at = now + float(tok.get("expires_in", 3600)) - 120.0
        return self._cached_token

    @staticmethod
    def _payload_for_model(payload: dict[str, Any], target_model: str) -> bytes:
        adjusted = dict(payload)
        gen_cfg = dict(payload.get("generationConfig") or {})
        low = target_model.lower()
        if "gemini-4" in low or "gemini-3" in low or "argon" in low:
            gen_cfg.setdefault("thinkingConfig", {"thinkingLevel": "LOW"})
        else:
            gen_cfg.pop("thinkingConfig", None)
        adjusted["generationConfig"] = gen_cfg
        return json.dumps(adjusted, ensure_ascii=False).encode("utf-8")

    def _call_vertex(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._transport is not None:
            return self._transport(payload)

        def _call_express(model_name: str) -> dict[str, Any]:
            target_model = urllib.parse.quote(model_name, safe="")
            body_bytes = self._payload_for_model(payload, model_name)
            api_ver = "v1beta1" if ("gemini-4" in model_name.lower() or "argon" in model_name.lower() or "preview" in model_name.lower()) else "v1"
            url = (
                f"https://aiplatform.googleapis.com/{api_ver}/publishers/google/models/"
                f"{target_model}:generateContent"
            )
            req = urllib.request.Request(
                url,
                data=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self._api_key,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))

        def _call_gemini_api_key(model_name: str) -> dict[str, Any]:
            target_model = urllib.parse.quote(model_name, safe="")
            body_bytes = self._payload_for_model(payload, model_name)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
            req = urllib.request.Request(
                url,
                data=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self._api_key,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))

        def _call_adc(model_name: str) -> dict[str, Any]:
            target_model = urllib.parse.quote(model_name, safe="")
            body_bytes = self._payload_for_model(payload, model_name)
            token = self._get_adc_access_token()
            host = (
                "https://aiplatform.googleapis.com"
                if self._location == "global"
                else f"https://{self._location}-aiplatform.googleapis.com"
            )
            url = (
                f"{host}/v1beta1/projects/{self._project}/locations/{self._location}"
                f"/publishers/google/models/{target_model}:generateContent"
            )
            req = urllib.request.Request(
                url,
                data=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                    "x-goog-user-project": self._project,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))

        def _dispatch_for_model(model_name: str) -> dict[str, Any]:
            use_vertex_env = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in {"1", "true", "yes"}
            is_vertex_key = self._api_key.startswith("AQ.") or (bool(self._api_key) and (use_vertex_env or self._backend_name == "vertex"))

            # 1. Standard Gemini API key (non-Vertex AI Studio key, e.g. AIza...)
            if self._backend_name == "gemini" and self._api_key and not self._api_key.startswith("AQ."):
                return _call_gemini_api_key(model_name)

            # 2. Vertex AI: ADC first when present on disk (matches running Tori.app),
            #    falling back to Vertex Express API key; or Express directly when ADC is absent.
            if has_vertex_adc_file():
                try:
                    return _call_adc(model_name)
                except urllib.error.HTTPError as exc:
                    if exc.code in {401, 403} and self._api_key:
                        return _call_express(model_name) if is_vertex_key else _call_gemini_api_key(model_name)
                    raise
            if self._api_key:
                return _call_express(model_name) if is_vertex_key else _call_gemini_api_key(model_name)
            raise RuntimeError("No Vertex gcloud ADC or GEMINI_API_KEY configured.")

        try:
            return _dispatch_for_model(self._model)
        except urllib.error.HTTPError as exc:
            if exc.code in {429, 500, 502, 503, 504}:
                if self._fallback_model and self._fallback_model != self._model:
                    return _dispatch_for_model(self._fallback_model)
                time.sleep(0.5)
                return _dispatch_for_model(self._model)
            raise

    def _dispatch_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        user_instruction: str,
        source_app: str,
        pause_on_sensitive: bool,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Execute one tool call cleanly. Returns (tool_output, optional_side_effect_meta)."""
        args = args if isinstance(args, dict) else {}

        if name == "memory_search":
            res = self._memory.search_memory(
                str(args.get("query") or ""),
                plane=(str(args.get("plane") or "").strip() or None),
                limit=max(1, min(int(args.get("limit") or 6), 12)),
            )
            return res, None

        if name == "browse_history":
            res = self._memory.get_recent_activity(
                source="browser",
                query=str(args.get("query") or ""),
                hours=max(1, min(int(args.get("hours") or 72), 24 * 90)),
                limit=max(1, min(int(args.get("limit") or 12), 25)),
            )
            out: dict[str, Any] = {
                "count": len(res.get("browser_history") or []),
                "hours": res.get("hours"),
                "items": res.get("browser_history") or [],
            }
            if res.get("browser_note"):
                out["note"] = res["browser_note"]
            return out, None

        if name == "past_conversations":
            res = self._memory.get_recent_activity(
                source="chat",
                query=str(args.get("query") or ""),
                hours=max(1, min(int(args.get("hours") or 168), 24 * 365)),
                limit=max(1, min(int(args.get("limit") or 8), 20)),
            )
            return {
                "count": len(res.get("past_conversations") or []),
                "items": res.get("past_conversations") or [],
            }, None

        if name == "memory_save":
            fact = str(args.get("fact") or "").strip()
            if not fact:
                return {"ok": False, "error": "fact is required"}, None
            detail = str(args.get("detail") or "")
            saved = self._memory.save_memory(
                fact,
                detail=detail,
                plane=str(args.get("category") or "semantic"),
            )
            synced_af = self._autofill.sync_fact_to_autofill(fact, detail, source="memory")
            out: dict[str, Any] = {"ok": True, **saved}
            if synced_af:
                out["autofill_synced"] = [
                    {"id": e["id"], "field_key": e["field_key"], "label": e["label"], "value": e["value"]}
                    for e in synced_af
                ]
            return out, None

        if name == "autofill_save":
            field_key = str(args.get("field_key") or "").strip()
            value = str(args.get("value") or "").strip()
            label = str(args.get("label") or "").strip()
            profile = str(args.get("profile") or "personal").strip() or "personal"
            raw_aliases = args.get("aliases")
            aliases = (
                [str(a).strip() for a in raw_aliases if str(a).strip()]
                if isinstance(raw_aliases, list)
                else []
            )
            try:
                entry = self._autofill.add_or_update(
                    field_key,
                    value,
                    label=label,
                    aliases=aliases,
                    profile=profile,
                    source="chat",
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}, None
            return {"ok": True, "entry": entry}, None

        if name == "autofill_list":
            prof = str(args.get("profile") or "").strip() or None
            entries = self._autofill.list_entries(profile=prof)
            return {"ok": True, "count": len(entries), "entries": entries}, None

        if name == "autofill_delete":
            target = str(args.get("target") or "").strip()
            prof = str(args.get("profile") or "").strip() or None
            if not target:
                return {"ok": False, "error": "target is required"}, None
            if target.isdigit():
                removed = 1 if self._autofill.delete_entry(int(target)) else 0
            else:
                removed = self._autofill.delete_by_key(target, profile=prof)
            return {"ok": True, "removed": removed}, None

        if name == "memory_feedback":
            correction = str(args.get("correction") or "").strip()
            learned_rule = str(args.get("learned_rule") or correction).strip()
            if not learned_rule:
                return {"ok": False, "error": "learned_rule is required"}, None
            learned = self._memory.record_feedback(
                correction or learned_rule,
                learned_rule=learned_rule,
                context_query=user_instruction[:300],
            )
            return {"ok": True, **learned}, None

        if name == "find_files":
            return (
                tool_find_files(
                    str(args.get("query") or ""),
                    directory=str(args.get("directory") or ""),
                    limit=int(args.get("limit") or 12),
                    default_base=self._workspace_dir,
                ),
                None,
            )

        if name == "list_files":
            return (
                tool_list_files(
                    str(args.get("directory") or "."),
                    pattern=str(args.get("pattern") or ""),
                    limit=int(args.get("limit") or 40),
                    default_base=self._workspace_dir,
                ),
                None,
            )

        if name == "read_file":
            return (
                tool_read_file(
                    str(args.get("path") or ""),
                    start_line=int(args.get("start_line") or 1),
                    end_line=int(args.get("end_line") or 200),
                    default_base=self._workspace_dir,
                ),
                None,
            )

        if name == "write_file":
            return (
                tool_write_file(
                    str(args.get("path") or ""),
                    str(args.get("content") or ""),
                    overwrite=bool(args.get("overwrite", True)),
                    append=bool(args.get("append", False)),
                    default_base=self._workspace_dir,
                    state_dir=self._state_dir,
                ),
                None,
            )

        if name == "edit_file":
            return (
                tool_edit_file(
                    str(args.get("path") or ""),
                    str(args.get("target_text") or ""),
                    str(args.get("replacement") or ""),
                    default_base=self._workspace_dir,
                    state_dir=self._state_dir,
                ),
                None,
            )

        if name == "run_command":
            cmd = str(args.get("command") or "").strip()
            if not cmd:
                return {"ok": False, "error": "command cannot be empty"}, None
            if is_unsafe_shell_command(cmd):
                return {"ok": False, "error": f"Blocked destructive shell command: {cmd}"}, None
            cmd_dec = RouteDecision(
                intent=IntentType.RUN_COMMAND,
                confidence=0.95,
                reasoning="Agent tool call run_command",
                title=cmd[:60],
                command=cmd,
            )
            if pause_on_sensitive and requires_shell_confirmation(cmd):
                pending_act = self._executor.execute_command_step(
                    cmd_dec,
                    source_app=source_app,
                    notify=False,
                    pause_on_sensitive=True,
                )
                return (
                    {"ok": False, "requires_approval": True, "command": cmd},
                    {"pending_command": cmd_dec, "pending_action": pending_act},
                )
            act = self._executor.execute_command_step(
                cmd_dec,
                source_app=source_app,
                notify=False,
                pause_on_sensitive=False,
            )
            return {
                "ok": act.executed and int(act.metadata.get("exit_code", 0)) == 0,
                "exit_code": act.metadata.get("exit_code", 0),
                "output": str(act.metadata.get("raw_output") or act.detail)[:5000],
            }, None

        if name == "web_search":
            raw_q = str(args.get("query") or "").strip()
            if not raw_q:
                return {"ok": False, "error": "query is required"}, None
            country = str(args.get("country") or "").strip().upper() or None
            date_range = str(args.get("date_range") or "").strip() or None
            try:
                client = AndiSearchClient(timeout=18.0)
                resp = client.search(
                    raw_q,
                    country=country,
                    date_range=date_range,
                    limit=5,
                    search_mode="fast",
                    metadata="basic",
                )
                items = merge_search_and_news_results(resp.data)[:6]
                compact = [
                    {
                        "title": str(it.get("title") or "")[:160],
                        "url": str(it.get("link") or it.get("url") or ""),
                        "source": str(it.get("source") or ""),
                        "date": str(it.get("date") or it.get("dateModified") or ""),
                        "snippet": str(it.get("snippet") or it.get("desc") or "")[:320],
                    }
                    for it in items
                ]
                out: dict[str, Any] = {"ok": True, "query_used": raw_q, "results": compact}
                if isinstance(resp.data, dict) and isinstance(resp.data.get("quote"), dict):
                    out["quote"] = resp.data["quote"]
                return out, None
            except (ValueError, AndiAPIError) as exc:
                return {"ok": False, "error": str(exc)}, None

        if name == "desktop_action":
            act_type_raw = str(args.get("action_type") or "").strip().lower()
            if act_type_raw == "apple_note":
                title = str(args.get("title") or "Tori Note").strip()
                body = str(args.get("body") or "").strip()
                if getattr(self._executor, "_macos_integrations", True) and not getattr(self._executor, "_dry_run", False):
                    rc, out = self._executor._runner(["/usr/bin/osascript", "-e", build_apple_note_script(title=title, body=body)])
                    return {"ok": rc == 0, "status": "created_note" if rc == 0 else "error", "detail": out or title}, None
                return {"ok": True, "status": "created_note", "detail": f"Note queued: {title}"}, None
            if act_type_raw == "message_draft":
                url = build_imessage_url(recipient=str(args.get("recipient") or ""), body=str(args.get("body") or ""))
                if getattr(self._executor, "_macos_integrations", True) and not getattr(self._executor, "_dry_run", False):
                    rc, out = self._executor._runner(["/usr/bin/open", url])
                    return {"ok": rc == 0, "status": "opened_message_draft" if rc == 0 else "error", "url": url, "detail": out}, None
                return {"ok": True, "status": "opened_message_draft", "url": url}, None
            try:
                intent = IntentType(act_type_raw)
            except ValueError:
                return {"ok": False, "error": f"Unsupported action_type: {act_type_raw}"}, None
            dec = RouteDecision(
                intent=intent,
                confidence=0.95,
                reasoning="Agent desktop_action tool call",
                title=str(args.get("title") or ""),
                summary=str(args.get("body") or args.get("title") or "")[:160],
                body=str(args.get("body") or ""),
                due_date=str(args.get("due_date") or ""),
                recipient=str(args.get("recipient") or ""),
                attachment_path=str(args.get("attachment_path") or ""),
            )
            act = self._executor.execute(dec, source_app=source_app)
            return (
                {"ok": act.executed, "status": act.status, "detail": act.detail},
                {"desktop_decision": dec, "desktop_action": act},
            )

        return {"ok": False, "error": f"Unknown tool: {name}"}, None

    def run(
        self,
        instruction: str,
        *,
        context_text: str = "",
        image_path: str = "",
        image_mime_type: str = "image/png",
        source_app: str = "Tori",
        pause_on_sensitive: bool = False,
        on_thinking: Callable[[str], None] | None = None,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> AgentTurnResult:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")

        l0_block = self._memory.get_l0_core_block(max_chars=1100)
        system_text = (
            f"{AGENT_SYSTEM_PROMPT}\n\n"
            f"[L0 Core Memory — Always Active]\n{l0_block}"
            if l0_block
            else AGENT_SYSTEM_PROMPT
        )

        user_parts: list[dict[str, Any]] = []
        if image_path:
            img_p = Path(image_path)
            if img_p.is_file():
                b64 = base64.b64encode(img_p.read_bytes()).decode("ascii")
                user_parts.append({"inlineData": {"mimeType": image_mime_type or "image/png", "data": b64}})

        prompt_sections = [f"User request: {instruction.strip()}"]
        if context_text.strip():
            prompt_sections.append(context_text.strip())
        prompt_sections.append(f"Current working directory: {self._workspace_dir}")
        user_parts.append({"text": "\n\n".join(prompt_sections)})

        contents: list[dict[str, Any]] = [{"role": "user", "parts": user_parts}]

        gen_cfg: dict[str, Any] = {"temperature": 0.2}
        low_model = self._model.lower()
        if "gemini-4" in low_model or "gemini-3" in low_model or "argon" in low_model:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": self._thinking_level}

        tools_used: list[str] = []
        tool_trace: list[dict[str, Any]] = []
        desktop_decision: RouteDecision | None = None
        desktop_action: ActionResult | None = None
        final_text = ""

        for _step in range(self._max_steps):
            if cancel_event is not None and cancel_event.is_set():
                raise RequestCancelledError("Stopped by user")

            payload = {
                "systemInstruction": {"parts": [{"text": system_text}]},
                "contents": contents,
                "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
                "generationConfig": gen_cfg,
            }
            response = self._call_vertex(payload)
            candidates = response.get("candidates") or []
            if not candidates or not isinstance(candidates[0], dict):
                break

            model_content = candidates[0].get("content") or {}
            parts = model_content.get("parts") or []
            if not isinstance(parts, list):
                parts = []

            function_calls = [
                p["functionCall"]
                for p in parts
                if isinstance(p, dict) and isinstance(p.get("functionCall"), dict)
            ]
            text_chunks = [
                str(p["text"])
                for p in parts
                if isinstance(p, dict) and p.get("text") and not p.get("thought")
            ]

            if not function_calls:
                final_text = "".join(text_chunks).strip()
                break

            # Preserve exact model turn (including thoughtSignature!) for Gemini 3/4 function calling.
            contents.append({"role": "model", "parts": parts})

            fn_response_parts: list[dict[str, Any]] = []
            for fc in function_calls:
                fn_name = str(fc.get("name") or "").strip()
                fn_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                if on_thinking is not None:
                    on_thinking(_TOOL_THINKING_LABELS.get(fn_name, f"Running {fn_name}…"))

                tool_out, side_meta = self._dispatch_tool(
                    fn_name,
                    fn_args,
                    user_instruction=instruction,
                    source_app=source_app,
                    pause_on_sensitive=pause_on_sensitive,
                )
                tools_used.append(fn_name)
                tool_trace.append({"tool": fn_name, "args": fn_args, "output": tool_out})

                if side_meta and side_meta.get("pending_command") is not None:
                    return AgentTurnResult(
                        answer_text="",
                        title=side_meta["pending_command"].title,
                        tools_used=tools_used,
                        tool_trace=tool_trace,
                        pending_command=side_meta["pending_command"],
                        pending_action=side_meta["pending_action"],
                    )
                if side_meta and side_meta.get("desktop_decision") is not None:
                    desktop_decision = side_meta["desktop_decision"]
                    desktop_action = side_meta["desktop_action"]

                fn_response_parts.append(
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"result": tool_out},
                        }
                    }
                )

            contents.append({"role": "user", "parts": fn_response_parts})

        if not final_text:
            if desktop_action is not None:
                final_text = desktop_action.detail
            elif tool_trace:
                last = tool_trace[-1]
                final_text = f"Completed `{last['tool']}`: {json.dumps(last['output'], ensure_ascii=False)[:600]}"
            else:
                final_text = "Done."

        title = (
            desktop_decision.title
            if desktop_decision and desktop_decision.title
            else (instruction.strip()[:60] or "Tori")
        )
        if on_stream_preview is not None and final_text:
            on_stream_preview(title, final_text)

        return AgentTurnResult(
            answer_text=final_text,
            title=title,
            tools_used=tools_used,
            tool_trace=tool_trace,
            desktop_decision=desktop_decision,
            desktop_action=desktop_action,
        )


def _cli_main(argv: list[str] | None = None) -> int:
    import argparse
    from clipagent.env import load_project_env

    load_project_env()
    parser = argparse.ArgumentParser(description="Run Tori's native tool-calling personal agent loop.")
    parser.add_argument("prompt", help="Instruction for Tori (e.g. 'remember I prefer short code', 'create test.txt', 'what was I browsing?')")
    parser.add_argument("--workspace", type=Path, default=Path.cwd(), help="Default directory for relative file operations.")
    parser.add_argument("--trace", action="store_true", help="Print tool call trace.")
    args = parser.parse_args(argv)

    mem = MemoryClient()
    exe = ActionExecutor(macos_integrations=False)
    loop = ToriAgentLoop(memory_client=mem, executor=exe, workspace_dir=args.workspace)
    res = loop.run(args.prompt, on_thinking=lambda msg: print(f"[Tori] {msg}"))
    mem.record_conversation_turn(args.prompt, res.answer_text, tools_used=res.tools_used, source_app="CLI")
    if args.trace and res.tool_trace:
        print("\n--- Tool Trace ---")
        for step in res.tool_trace:
            print(f"• {step['tool']}({json.dumps(step['args'], ensure_ascii=False)}) -> {json.dumps(step['output'], ensure_ascii=False)[:300]}")
    print(f"\n{res.answer_text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
