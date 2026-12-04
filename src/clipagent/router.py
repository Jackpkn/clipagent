from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Protocol
import urllib.error
import urllib.parse
import urllib.request

from clipagent.integrations import extract_first_email, list_recent_local_files
from clipagent.models import ClipboardSnapshot, EnrichedEvent, IntentType, RouteDecision

StreamPreviewCallback = Callable[[str, str], None]


class RequestCancelledError(Exception):
    """Raised when an active LLM stream or agentic route is cancelled by the user."""

DEFAULT_GEMINI_MODEL = "gemini-4-argon"
DEFAULT_VERTEX_PROJECT = "aisre-509712"
DEFAULT_VERTEX_LOCATION = "global"

ROUTER_SYSTEM_PROMPT = """You are Tori, an autonomous frontier macOS AI companion powered by Gemini 4 Argon.
Understand the user's intent and return ONE JSON object:
{
  "intent": "answer" | "todo_task" | "calendar_event" | "chat_reply" | "gmail_compose" | "run_command" | "ignore",
  "title": "short title (or email Subject line when intent is gmail_compose)",
  "body": "clear explanation, search synthesis, or drafted message/email body",
  "summary": "short human summary",
  "confidence": 0.0 to 1.0,
  "reasoning": "one concise sentence",
  "due_date": "ISO date or human deadline/time phrase if applicable (e.g. 'tomorrow 5pm')",
  "recipient": "recipient email address when intent is gmail_compose, else ''",
  "attachment_path": "exact file path from Available Local Files when the user wants to attach or locate a local file, else ''",
  "attachment_query": "general Spotlight search keywords if the requested local file is not in Available Local Files, else ''",
  "command": "macOS zsh command or osascript one-liner when intent is run_command"
}
Core behavior:
- Context & Memory intelligence: Clipboard, screenshot, `[Personal Memory Context]`, and Available Local Files are real local context from the user's Mac (including saved preferences, past conversations, and privacy-filtered browsing history). Use `[Personal Memory Context]` directly when relevant and NEVER say "As an AI, I do not have access to your personal browsing history or past interactions." Ignore unrelated clipboard/file context.
- "answer": Default for "explain", "summarize", questions, code/error analysis, or web searches. Put a clear, direct answer in `body` (never overwrites the user's clipboard). Use Google Search automatically ONLY when live/external facts are needed.
- "todo_task": Use whenever the user says "remind me" or asks for a task/reminder. If they just say "remind me", extract the task `title` and `due_date` automatically from the copied/screenshot content.
- "calendar_event": Use when scheduling a meeting or calendar block.
- "gmail_compose": Use whenever the user asks to email someone, open/compose/send via Gmail, or turn a draft into an email. Extract `recipient` from the prompt, previous output, or clipboard context; put a natural email Subject in `title`; put the clean ready-to-send email body in `body` (written directly to the recipient); if the user wants to attach or find any local file (regardless of filename or extension), pick the best semantic match from `Available Local Files` into `attachment_path` (or provide general Spotlight search terms in `attachment_query` if not listed).
- "chat_reply": Use ONLY when the user explicitly wants ready-to-paste text copied to their clipboard (e.g. "reply", "rewrite", "translate") and did NOT ask to open Gmail or send an email.
- "run_command": Agentic macOS `zsh` / `osascript` tool step. When you emit `"intent": "run_command"` with `command`, Tori executes it and returns `[Command Execution Observation]` (`exit_code` + `output`) back to you in the next turn:
  1. Check `Available Local Files` first before running shell file searches. When searching via shell, exclude `.git`, `node_modules`, `Library`, `cache`, and `plugins`, and never `open -R` an unverified `head -n 1` wildcard match.
  2. When `[Command Execution Observation]` is present, inspect what actually returned: if it missed, matched an unrelated file, or needs a follow-up step (e.g. reading file contents or revealing a verified path with `open -R`), emit another `"run_command"` or transition to `"gmail_compose"` / `"todo_task"` / `"calendar_event"` / `"chat_reply"`.
  3. Once finished, return `"intent": "answer"` (or the requested action intent) and clearly tell the user in `body` what the command actually returned and accomplished — never output pre-execution `"Searching..."` text or raw `"Found: ..."` dumps.
Output ONLY valid JSON."""

_CALENDAR_RE = re.compile(
    r"\b(schedule|meeting|calendar|call at|sync at|zoom|meet invite)\b",
    re.IGNORECASE,
)
_TODO_RE = re.compile(
    r"\b(todo|to-do|action item|remind me(?:\s+to)?|don't forget to|need to|task:|deadline|by tomorrow)\b",
    re.IGNORECASE,
)
_REPLY_RE = re.compile(
    r"^(?:reply|draft reply|write a reply|rewrite|polish|translate)\b",
    re.IGNORECASE,
)
_GMAIL_RE = re.compile(
    r"\b(gmail|send\s+(?:the\s+|an?\s+|this\s+)?(?:email|mail)|email\s+this|open\s+(?:in\s+)?gmail)\b",
    re.IGNORECASE,
)
_LOCAL_FILES_CUE_RE = re.compile(
    r"\b(attach\w*|attachment\w*|file\w*|folder\w*|director\w*|download\w*|document\w*|desktop|"
    r"pdf|docx?|xlsx?|csv|pptx?|zip|tar|dmg|pkg|resume|cv|invoice\w*|receipt\w*|report\w*|"
    r"slide\w*|deck|spreadsheet\w*|finder|locate|open\s+[^\s]+|email\w*|mail\w*|gmail|"
    r"send\s+(?:it|this|that|the|my|a))\b",
    re.IGNORECASE,
)
_WEB_SEARCH_CUE_RE = re.compile(
    r"\b(search|look\s+up|lookup|google|web|news|headline\w*|weather|forecast|temperature|"
    r"latest|recent\w*|current(?:ly)?|today(?:'s)?|right\s+now|what\s+time|time\s+in|"
    r"price\w*|stock\w*|ticker|market|crypto|bitcoin|btc|eth|exchange\s+rate|convert\s+\d|"
    r"score\w*|standings|who\s+won|who\s+is|who\s+was|where\s+is|when\s+(?:is|was|did|does)|"
    r"what\s+happened|release\s+date|version\s+of|ceo\s+of|population\s+of|202[5-9])\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB_RE = re.compile(r"\b(search|look\s+up|lookup|google)\b", re.IGNORECASE)
_DUE_PHRASE_RE = re.compile(
    r"\b((?:tomorrow|today|tonight)(?:\s+(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?|"
    r"in\s+\d+\s*(?:min|mins|minutes|hour|hours)|"
    r"(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)|"
    r"(?:by|before|on)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow(?:\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?))\b",
    re.IGNORECASE,
)


class RouterBackend(Protocol):
    name: str

    def classify(self, event: EnrichedEvent) -> RouteDecision: ...


def _extract_instruction_line(raw_text: str) -> str:
    first = raw_text.strip().splitlines()[0] if raw_text.strip() else ""
    return re.sub(r"^user instruction:\s*", "", first, flags=re.IGNORECASE).strip()


def _should_inject_local_files(event: EnrichedEvent) -> bool:
    if event.trigger_mode not in {"inline_prompt", "voice_prompt"}:
        return False
    raw = event.snapshot.text or ""
    if "[Command Execution Observation]" in raw:
        return True
    return bool(_LOCAL_FILES_CUE_RE.search(raw))


def _should_enable_google_search(event: EnrichedEvent) -> bool:
    if event.trigger_mode not in {"inline_prompt", "voice_prompt"}:
        return False
    if event.snapshot.has_image:
        return False
    raw = event.snapshot.text or ""
    if (
        "[Fetched Web Page Content for Copied URL:" in raw
        or "[Copied Finder File(s) Context]:" in raw
        or "[Command Execution Observation]" in raw
    ):
        return False
    instr = _extract_instruction_line(raw)
    if not instr:
        return False
    if (
        _TODO_RE.search(instr)
        or _CALENDAR_RE.search(instr)
        or _GMAIL_RE.search(instr)
        or _REPLY_RE.search(instr)
    ) and not _EXPLICIT_WEB_RE.search(instr):
        return False
    return bool(_WEB_SEARCH_CUE_RE.search(instr))


def format_router_prompt(
    event: EnrichedEvent,
    *,
    local_files: list[Path] | None = None,
) -> str:
    parts = [
        f"Source App: {event.snapshot.frontmost_app}",
        f"Trigger Mode: {event.trigger_mode}",
    ]
    if event.snapshot.image_path and not event.snapshot.text.strip():
        parts.append("Copied Content: [Screenshot Image Attached]")
    elif event.snapshot.text.strip():
        parts.append(f"Input:\n{event.snapshot.text}")
    if event.snapshot.ocr_text.strip():
        parts.append(f"Screenshot OCR Text:\n{event.snapshot.ocr_text.strip()}")
    if event.trigger_mode in {"inline_prompt", "voice_prompt"} and (
        local_files is not None or _should_inject_local_files(event)
    ):
        files = local_files if local_files is not None else list_recent_local_files(limit=180)
        if files:
            listing = "\n".join(f"- {p}" for p in files)
            parts.append(
                "Available Local Files (~/Downloads, ~/Documents, ~/Desktop — pick exact `attachment_path` ONLY when the user wants to attach, send, or locate a local file):\n"
                f"{listing}"
            )
    return "\n\n".join(parts)


def _build_gemini_user_parts(event: EnrichedEvent, prompt: str) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if event.snapshot.image_path:
        img_file = Path(event.snapshot.image_path)
        if img_file.is_file():
            b64 = base64.b64encode(img_file.read_bytes()).decode("ascii")
            mime = event.snapshot.image_mime_type or "image/png"
            parts.append({"inlineData": {"mimeType": mime, "data": b64}})
    parts.append({"text": prompt})
    return parts


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _extract_json_dict(raw: str) -> dict[str, Any] | None:
    cleaned = _strip_json_fences(raw)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        snippet = _strip_json_fences(cleaned[start : end + 1])
        try:
            obj = json.loads(snippet)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


def extract_candidate_json_text(response_body: dict[str, Any]) -> str:
    candidate = response_body["candidates"][0]
    parts = candidate["content"]["parts"]
    chosen_text = ""
    for part in reversed(parts):
        if not part.get("thought") and part.get("text"):
            chosen_text = str(part["text"])
            break
    if not chosen_text:
        chosen_text = str(parts[-1]["text"])

    chunks = (candidate.get("groundingMetadata") or {}).get("groundingChunks") or []
    sources: list[str] = []
    for ch in chunks:
        web = ch.get("web") if isinstance(ch, dict) else None
        if isinstance(web, dict):
            title = str(web.get("title") or "").strip()
            uri = str(web.get("uri") or "").strip()
            label = title or uri
            if label and label not in sources:
                sources.append(label)
    if not sources:
        return chosen_text

    parsed = _extract_json_dict(chosen_text)
    if parsed is not None:
        parsed["_grounding_sources"] = sources[:4]
        return json.dumps(parsed, ensure_ascii=False)
    return f"{chosen_text.rstrip()}\n\nSources: {', '.join(sources[:4])}"


_SIMPLE_ESCAPES = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
}


def _decode_partial_json_string_field(src: str, key: str) -> str | None:
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"', src)
    if match is None:
        return None
    out: list[str] = []
    idx = match.end()
    length = len(src)
    while idx < length:
        ch = src[idx]
        if ch == '"':
            break
        if ch != "\\":
            out.append(ch)
            idx += 1
            continue
        if idx + 1 >= length:
            break
        esc = src[idx + 1]
        if esc in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[esc])
            idx += 2
        elif esc == "u":
            if idx + 6 > length:
                break
            hex_part = src[idx + 2 : idx + 6]
            try:
                out.append(chr(int(hex_part, 16)))
            except ValueError:
                break
            idx += 6
        else:
            out.append(esc)
            idx += 2
    raw_decoded = "".join(out)
    return raw_decoded.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def extract_partial_answer_stream(partial_text: str) -> tuple[str, str] | None:
    cleaned = _strip_json_fences(partial_text)
    if not cleaned:
        return None
    brace_pos = cleaned.find("{")
    if brace_pos != -1:
        json_slice = cleaned[brace_pos:]
        intent_match = re.search(r'"intent"\s*:\s*"([a-zA-Z_]+)"', json_slice)
        if intent_match is None or intent_match.group(1).lower() != "answer":
            return None
        body = _decode_partial_json_string_field(json_slice, "body")
        if body is None or len(body.strip()) < 3:
            return None
        title = (_decode_partial_json_string_field(json_slice, "title") or "").strip() or "Answer"
        return (title[:72], body)
    if not cleaned.startswith("`") and len(cleaned) >= 18 and '"intent"' not in cleaned:
        return ("Answer", cleaned)
    return None


class _StreamPreviewEmitter:
    """Shared throttled preview & cancellation tracker for SSE/NDJSON model streams."""

    def __init__(
        self,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
        throttle_sec: float = 0.04,
    ) -> None:
        self._on_stream_preview = on_stream_preview
        self._cancel_event = cancel_event
        self._throttle_sec = throttle_sec
        self._acc_text: list[str] = []
        self._last_emit = 0.0
        self._last_emitted_len = 0

    def check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")

    def push(self, token: str) -> None:
        if not token:
            return
        self._acc_text.append(token)
        if self._on_stream_preview is None:
            return
        joined = "".join(self._acc_text)
        now_mono = time.monotonic()
        if len(joined) != self._last_emitted_len and (now_mono - self._last_emit >= self._throttle_sec):
            preview = extract_partial_answer_stream(joined)
            if preview is not None:
                self._on_stream_preview(preview[0], preview[1])
                self._last_emit = now_mono
                self._last_emitted_len = len(joined)

    def finalize(self, fallback_text: str = "") -> str:
        chosen_text = "".join(self._acc_text) or fallback_text
        if self._on_stream_preview is not None and chosen_text:
            preview = extract_partial_answer_stream(chosen_text)
            if preview is not None:
                self._on_stream_preview(preview[0], preview[1])
        return chosen_text


def consume_vertex_sse_stream(
    raw_lines: Any,
    *,
    on_stream_preview: StreamPreviewCallback | None = None,
    cancel_event: threading.Event | None = None,
    throttle_sec: float = 0.04,
) -> str:
    emitter = _StreamPreviewEmitter(
        on_stream_preview=on_stream_preview,
        cancel_event=cancel_event,
        throttle_sec=throttle_sec,
    )
    thought_fallback: list[str] = []
    sources: list[str] = []

    for raw_line in raw_lines:
        emitter.check_cancelled()
        line = (
            raw_line.decode("utf-8", errors="replace")
            if isinstance(raw_line, (bytes, bytearray))
            else str(raw_line)
        ).strip()
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str or data_str == "[DONE]":
            continue
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        candidates = chunk.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            continue
        cand = candidates[0]
        parts = (cand.get("content") or {}).get("parts") or []
        for part in parts:
            if not isinstance(part, dict) or not part.get("text"):
                continue
            txt = str(part["text"])
            if part.get("thought"):
                thought_fallback.append(txt)
            else:
                emitter.push(txt)

        g_chunks = (cand.get("groundingMetadata") or {}).get("groundingChunks") or []
        for gch in g_chunks:
            web = gch.get("web") if isinstance(gch, dict) else None
            if isinstance(web, dict):
                label = str(web.get("title") or web.get("uri") or "").strip()
                if label and label not in sources:
                    sources.append(label)

    chosen_text = emitter.finalize("".join(thought_fallback))
    if not sources:
        return chosen_text
    parsed = _extract_json_dict(chosen_text)
    if parsed is not None:
        parsed["_grounding_sources"] = sources[:4]
        return json.dumps(parsed, ensure_ascii=False)
    return f"{chosen_text.rstrip()}\n\nSources: {', '.join(sources[:4])}"


def consume_ollama_sse_stream(
    raw_lines: Any,
    *,
    on_stream_preview: StreamPreviewCallback | None = None,
    cancel_event: threading.Event | None = None,
    throttle_sec: float = 0.04,
) -> str:
    """Consume OpenAI-style SSE or Ollama NDJSON lines incrementally into partial answer previews."""
    emitter = _StreamPreviewEmitter(
        on_stream_preview=on_stream_preview,
        cancel_event=cancel_event,
        throttle_sec=throttle_sec,
    )
    reasoning_fallback: list[str] = []

    for raw_line in raw_lines:
        emitter.check_cancelled()
        line = (
            raw_line.decode("utf-8", errors="replace")
            if isinstance(raw_line, (bytes, bytearray))
            else str(raw_line)
        ).strip()
        if not line:
            continue
        if line.startswith("data:"):
            data_str = line[5:].strip()
        elif line.startswith("{"):
            data_str = line
        else:
            continue
        if not data_str or data_str == "[DONE]":
            continue
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue

        choices = chunk.get("choices") or []
        if choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta") or choices[0].get("message") or {}
            if isinstance(delta, dict):
                content = delta.get("content")
                if isinstance(content, str) and content:
                    emitter.push(content)
                reasoning = delta.get("reasoning") or delta.get("thinking")
                if isinstance(reasoning, str) and reasoning:
                    reasoning_fallback.append(reasoning)
            continue

        msg = chunk.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, str) and content:
                emitter.push(content)
            thinking = msg.get("thinking")
            if isinstance(thinking, str) and thinking:
                reasoning_fallback.append(thinking)
        elif isinstance(chunk.get("response"), str) and chunk["response"]:
            emitter.push(chunk["response"])

    return emitter.finalize("".join(reasoning_fallback))


def parse_route_decision(raw_json: str) -> RouteDecision:
    data = _extract_json_dict(raw_json)
    if data is None:
        plain = _strip_json_fences(raw_json)
        if plain:
            return RouteDecision(
                intent=IntentType.ANSWER,
                confidence=0.90,
                reasoning="Direct grounded response",
                title="Answer",
                summary=plain[:120],
                body=plain,
            )
        raise ValueError("LLM response did not contain valid JSON")

    raw_intent = str(data.get("intent", "ignore")).lower().strip()
    try:
        intent = IntentType(raw_intent)
    except ValueError:
        intent = IntentType.ANSWER if data.get("body") else IntentType.IGNORE

    raw_cmd = str(data.get("command") or "").strip()
    if raw_cmd and intent == IntentType.IGNORE:
        intent = IntentType.RUN_COMMAND

    try:
        confidence = float(data.get("confidence", 0.9))
    except (TypeError, ValueError):
        confidence = 0.9
    confidence = max(0.0, min(1.0, confidence))

    body_str = str(data.get("body") or "")
    sources = data.get("_grounding_sources")
    if isinstance(sources, list) and sources:
        src_line = ", ".join(str(s) for s in sources[:4] if s)
        if src_line and "Sources:" not in body_str:
            body_str = f"{body_str.rstrip()}\n\nSources: {src_line}".strip()

    raw_recipient = str(data.get("recipient") or data.get("to") or "").strip()
    raw_attachment_path = str(data.get("attachment_path") or "").strip()
    raw_attachment_query = str(data.get("attachment_query") or data.get("attachment") or "").strip()

    return RouteDecision(
        intent=intent,
        confidence=confidence,
        reasoning=str(data.get("reasoning") or ""),
        title=str(data.get("title") or ""),
        summary=str(data.get("summary") or ""),
        body=body_str,
        due_date=str(data.get("due_date") or ""),
        recipient=raw_recipient,
        attachment_path=raw_attachment_path,
        attachment_query=raw_attachment_query,
        command=raw_cmd,
    )


def has_vertex_adc_file(adc_path: Path | None = None) -> bool:
    target = adc_path or (Path.home() / ".config" / "gcloud" / "application_default_credentials.json")
    return target.is_file()


class VertexRouterBackend:
    """Routes text, screenshot, & search events via Vertex AI (gemini-4-argon)."""

    name = "vertex"

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        project: str | None = None,
        location: str | None = None,
        thinking_level: str = "LOW",
        timeout: float = 16.0,
        max_retries: int = 1,
        retry_delay: float = 0.25,
        fallback_model: str | None = None,
        transport: Callable[[str, str], str] | None = None,
    ) -> None:
        self._model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        self._api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        self._project = project or os.environ.get("GOOGLE_CLOUD_PROJECT") or DEFAULT_VERTEX_PROJECT
        self._location = location or os.environ.get("GOOGLE_CLOUD_LOCATION") or DEFAULT_VERTEX_LOCATION
        self._thinking_level = thinking_level
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._fallback_model = (
            fallback_model
            if fallback_model is not None
            else ("gemini-2.5-flash" if self._model == DEFAULT_GEMINI_MODEL else "")
        )
        self._transport = transport
        self._cached_token: str = ""
        self._token_expires_at: float = 0.0

    def _generation_config(
        self,
        *,
        enable_google_search: bool = False,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        target_model = (model_override or self._model).lower()
        gen_cfg: dict[str, Any] = {"temperature": 0.1}
        if not enable_google_search:
            gen_cfg["responseMimeType"] = "application/json"
        if "gemini-4" in target_model or "gemini-3" in target_model or "argon" in target_model:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": self._thinking_level}
        elif "2.5" in target_model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        return gen_cfg

    def _build_request_body(self, prompt: str) -> bytes:
        return json.dumps(
            {
                "systemInstruction": {"parts": [{"text": ROUTER_SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": self._generation_config(),
            }
        ).encode("utf-8")

    def _build_event_request_body(
        self,
        event: EnrichedEvent,
        *,
        enable_google_search: bool = False,
        model_override: str | None = None,
    ) -> bytes:
        prompt = format_router_prompt(event)
        user_parts = _build_gemini_user_parts(event, prompt)
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": ROUTER_SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": user_parts}],
            "generationConfig": self._generation_config(
                enable_google_search=enable_google_search,
                model_override=model_override,
            ),
        }
        if enable_google_search:
            payload["tools"] = [{"googleSearch": {}}]
        return json.dumps(payload).encode("utf-8")

    def _get_adc_access_token(self) -> str:
        now = time.time()
        if self._cached_token and now < self._token_expires_at:
            return self._cached_token

        adc_file = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
        if not adc_file.is_file():
            raise RuntimeError("Vertex ADC file not found at ~/.config/gcloud/application_default_credentials.json")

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
            tok_payload = json.loads(resp.read().decode("utf-8"))

        self._cached_token = str(tok_payload["access_token"])
        self._token_expires_at = now + float(tok_payload.get("expires_in", 3600)) - 120.0
        return self._cached_token

    def _call_adc_endpoint(
        self,
        body_bytes: bytes,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
        model_override: str | None = None,
        request_timeout: float | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        token = self._get_adc_access_token()
        host = (
            "https://aiplatform.googleapis.com"
            if self._location == "global"
            else f"https://{self._location}-aiplatform.googleapis.com"
        )
        use_sse = on_stream_preview is not None or cancel_event is not None
        suffix = ":streamGenerateContent?alt=sse" if use_sse else ":generateContent"
        target_model = model_override or self._model
        url = (
            f"{host}/v1beta1/projects/{self._project}/locations/{self._location}"
            f"/publishers/google/models/{target_model}{suffix}"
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
        eff_timeout = request_timeout if request_timeout is not None else self._timeout
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            if use_sse:
                return consume_vertex_sse_stream(
                    resp,
                    on_stream_preview=on_stream_preview,
                    cancel_event=cancel_event,
                )
            return extract_candidate_json_text(json.loads(resp.read().decode("utf-8")))

    def _call_express_endpoint(
        self,
        body_bytes: bytes,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
        model_override: str | None = None,
        request_timeout: float | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        use_sse = on_stream_preview is not None or cancel_event is not None
        target_model = model_override or self._model
        if use_sse:
            url = (
                f"https://aiplatform.googleapis.com/v1beta1/publishers/google/models/"
                f"{target_model}:streamGenerateContent?alt=sse&key={self._api_key}"
            )
        else:
            url = (
                f"https://aiplatform.googleapis.com/v1beta1/publishers/google/models/"
                f"{target_model}:generateContent?key={self._api_key}"
            )
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        eff_timeout = request_timeout if request_timeout is not None else self._timeout
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            if use_sse:
                return consume_vertex_sse_stream(
                    resp,
                    on_stream_preview=on_stream_preview,
                    cancel_event=cancel_event,
                )
            return extract_candidate_json_text(json.loads(resp.read().decode("utf-8")))

    def _send_body_bytes(
        self,
        body_bytes: bytes,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
        model_override: str | None = None,
        request_timeout: float | None = None,
    ) -> str:
        extra_kwargs: dict[str, Any] = {}
        if on_stream_preview is not None:
            extra_kwargs["on_stream_preview"] = on_stream_preview
        if cancel_event is not None:
            extra_kwargs["cancel_event"] = cancel_event
        if model_override is not None:
            extra_kwargs["model_override"] = model_override
        if request_timeout is not None:
            extra_kwargs["request_timeout"] = request_timeout

        if has_vertex_adc_file():
            try:
                return self._call_adc_endpoint(body_bytes, **extra_kwargs)
            except urllib.error.HTTPError:
                if self._api_key:
                    return self._call_express_endpoint(body_bytes, **extra_kwargs)
                raise

        if self._api_key:
            return self._call_express_endpoint(body_bytes, **extra_kwargs)

        raise RuntimeError(
            "Vertex AI requires either `gcloud auth application-default login` "
            "or a valid Vertex Express GEMINI_API_KEY."
        )

    def _classify_once(
        self,
        event: EnrichedEvent,
        *,
        use_search: bool,
        on_stream_preview: StreamPreviewCallback | None,
        cancel_event: threading.Event | None,
        model_override: str | None = None,
        request_timeout: float | None = None,
    ) -> str:
        extra: dict[str, Any] = {}
        if model_override is not None:
            extra["model_override"] = model_override
        if request_timeout is not None:
            extra["request_timeout"] = request_timeout
        try:
            return self._send_body_bytes(
                self._build_event_request_body(
                    event,
                    enable_google_search=use_search,
                    model_override=model_override,
                ),
                on_stream_preview=on_stream_preview,
                cancel_event=cancel_event,
                **extra,
            )
        except urllib.error.HTTPError as http_exc:
            if use_search and http_exc.code == 400:
                return self._send_body_bytes(
                    self._build_event_request_body(
                        event,
                        enable_google_search=False,
                        model_override=model_override,
                    ),
                    on_stream_preview=on_stream_preview,
                    cancel_event=cancel_event,
                    **extra,
                )
            raise

    def classify(
        self,
        event: EnrichedEvent,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RouteDecision:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        prompt = format_router_prompt(event)
        use_search = _should_enable_google_search(event)
        eff_timeout = (
            max(self._timeout, 20.0)
            if (event.snapshot.has_image and self._timeout < 20.0)
            else None
        )
        last_err: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise RequestCancelledError("Stopped by user")
            try:
                if self._transport is not None:
                    raw = self._transport(prompt, self._model)
                else:
                    raw = self._classify_once(
                        event,
                        use_search=use_search,
                        on_stream_preview=on_stream_preview,
                        cancel_event=cancel_event,
                        request_timeout=eff_timeout,
                    )
                return parse_route_decision(raw)
            except RequestCancelledError:
                raise
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code not in {429, 500, 502, 503, 504} or attempt >= self._max_retries:
                    break
            except TimeoutError as exc:
                last_err = exc
                if (
                    (self._transport is None and self._fallback_model and self._fallback_model != self._model)
                    or attempt >= self._max_retries
                ):
                    break
            except urllib.error.URLError as exc:
                last_err = exc
                if attempt >= self._max_retries:
                    break
            if self._retry_delay > 0:
                time.sleep(self._retry_delay * (attempt + 1))

        if (
            self._transport is None
            and self._fallback_model
            and self._fallback_model != self._model
            and isinstance(last_err, (TimeoutError, urllib.error.URLError, urllib.error.HTTPError))
            and (
                not isinstance(last_err, urllib.error.HTTPError)
                or last_err.code in {429, 500, 502, 503, 504}
            )
            and (cancel_event is None or not cancel_event.is_set())
        ):
            raw_fb = self._classify_once(
                event,
                use_search=use_search,
                on_stream_preview=on_stream_preview,
                cancel_event=cancel_event,
                model_override=self._fallback_model,
                request_timeout=eff_timeout,
            )
            return parse_route_decision(raw_fb)

        assert last_err is not None
        raise last_err

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        if self._transport is not None:
            return self._transport(user_prompt)
        gen_cfg: dict[str, Any] = {"temperature": 0.15}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        body = json.dumps(
            {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": gen_cfg,
            }
        ).encode("utf-8")
        return self._send_body_bytes(
            body,
            cancel_event=cancel_event,
            request_timeout=min(self._timeout, 15.0),
        )


class OllamaRouterBackend:
    name = "ollama"

    def __init__(
        self,
        *,
        model: str = "gemma4:26b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 45.0,
        transport: Callable[[str], str] | None = None,
    ) -> None:
        self._model = model
        self._explicit_model = model != "gemma4:26b"
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def _resolve_installed_model(self) -> str | None:
        skip = ("embed", "nomic", "bge", "minilm", "flux", "sdxl", "whisper")
        try:
            req = urllib.request.Request(f"{self._base_url}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            names = [
                str(m.get("name", "")).strip()
                for m in (data.get("models") or [])
                if isinstance(m, dict) and m.get("name")
            ]
            chat = [n for n in names if n and not any(s in n.lower() for s in skip)]
            if not chat:
                return None
            if self._model in chat:
                return self._model
            for prefix in ("gemma4:latest", "gemma4:", "gemma", "qwen", "llama", "mistral"):
                for n in chat:
                    if n.lower().startswith(prefix):
                        return n
            return chat[0]
        except Exception:
            return None

    def _build_user_content(self, event: EnrichedEvent, prompt: str) -> Any:
        if event.snapshot.image_path:
            img_file = Path(event.snapshot.image_path)
            if img_file.is_file():
                b64 = base64.b64encode(img_file.read_bytes()).decode("ascii")
                mime = event.snapshot.image_mime_type or "image/png"
                return [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ]
        return prompt

    def _send_event(
        self,
        event: EnrichedEvent,
        prompt: str,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        use_stream = on_stream_preview is not None or cancel_event is not None
        user_content = self._build_user_content(event, prompt)
        for attempt in range(2):
            payload = json.dumps(
                {
                    "model": self._model,
                    "response_format": {"type": "json_object"},
                    "stream": use_stream,
                    "messages": [
                        {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0.1,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{self._base_url}/v1/chat/completions",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    if use_stream:
                        return consume_ollama_sse_stream(
                            resp,
                            on_stream_preview=on_stream_preview,
                            cancel_event=cancel_event,
                        )
                    body = json.loads(resp.read().decode("utf-8"))
                return body["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and attempt == 0 and not self._explicit_model:
                    candidate = self._resolve_installed_model()
                    if candidate and candidate != self._model:
                        self._model = candidate
                        continue
                raise
        raise RuntimeError("Ollama request did not complete")

    def _default_transport(self, prompt: str) -> str:
        dummy_event = EnrichedEvent(
            snapshot=ClipboardSnapshot(change_count=0, text=prompt, frontmost_app="Tori")
        )
        return self._send_event(dummy_event, prompt)

    def classify(
        self,
        event: EnrichedEvent,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RouteDecision:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        prompt = format_router_prompt(event)
        if self._transport is not None:
            return parse_route_decision(self._transport(prompt))
        return parse_route_decision(
            self._send_event(
                event,
                prompt,
                on_stream_preview=on_stream_preview,
                cancel_event=cancel_event,
            )
        )

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        if self._transport is not None:
            return self._transport(user_prompt)
        body_dict: dict[str, Any] = {
            "model": self._model,
            "temperature": 0.15,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            body_dict["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            f"{self._base_url}/v1/chat/completions",
            data=json.dumps(body_dict).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=min(self._timeout, 18.0)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return str(body["choices"][0]["message"]["content"] or "")


class GeminiRouterBackend:
    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 18.0,
        transport: Callable[[str], str] | None = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self._model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        self._timeout = timeout
        self._transport = transport

    def _send_event(
        self,
        event: EnrichedEvent,
        prompt: str,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        if self._api_key.startswith("AQ."):
            vb = VertexRouterBackend(model=self._model, api_key=self._api_key)
            return vb._send_body_bytes(
                vb._build_event_request_body(event),
                on_stream_preview=on_stream_preview,
                cancel_event=cancel_event,
            )

        use_sse = on_stream_preview is not None or cancel_event is not None
        if use_sse:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{self._model}:streamGenerateContent?alt=sse&key={self._api_key}"
            )
        else:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{self._model}:generateContent?key={self._api_key}"
            )
        payload = json.dumps(
            {
                "systemInstruction": {"parts": [{"text": ROUTER_SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": _build_gemini_user_parts(event, prompt)}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.1,
                },
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            if use_sse:
                return consume_vertex_sse_stream(
                    resp,
                    on_stream_preview=on_stream_preview,
                    cancel_event=cancel_event,
                )
            body = json.loads(resp.read().decode("utf-8"))
        return extract_candidate_json_text(body)

    def classify(
        self,
        event: EnrichedEvent,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RouteDecision:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        prompt = format_router_prompt(event)
        if self._transport is not None:
            return parse_route_decision(self._transport(prompt))
        return parse_route_decision(
            self._send_event(
                event,
                prompt,
                on_stream_preview=on_stream_preview,
                cancel_event=cancel_event,
            )
        )

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        if self._transport is not None:
            return self._transport(user_prompt)
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        if self._api_key.startswith("AQ."):
            vb = VertexRouterBackend(model=self._model, api_key=self._api_key)
            return vb.generate_text(
                system_prompt,
                user_prompt,
                json_mode=json_mode,
                cancel_event=cancel_event,
            )
        gen_cfg: dict[str, Any] = {"temperature": 0.15}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self._model}:generateContent?key={self._api_key}"
        )
        payload = json.dumps(
            {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": gen_cfg,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=min(self._timeout, 15.0)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return extract_candidate_json_text(body)


class RuleBasedRouterBackend:
    """Fast local heuristic router for offline fallback & unit tests."""

    name = "rules"

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        return ""

    def classify(self, event: EnrichedEvent) -> RouteDecision:
        raw_text = event.snapshot.text.strip()
        ocr_text = event.snapshot.ocr_text.strip()

        for marker in ("Previous Tori output to refine:\n", "Previous ClipAgent output to refine:\n"):
            if marker in raw_text:
                parts = raw_text.split(marker, 1)
                instr_part = parts[0].replace("User instruction:", "").strip()
                prev_body = parts[1].strip()
                if _GMAIL_RE.search(instr_part):
                    recipient = extract_first_email(f"{instr_part}\n{prev_body}")
                    return RouteDecision(
                        intent=IntentType.GMAIL_COMPOSE,
                        confidence=0.92,
                        reasoning="Offline fallback Gmail compose from previous draft.",
                        title="Following up",
                        summary=prev_body[:100],
                        body=prev_body,
                        recipient=recipient,
                    )
                refined = f"{prev_body}\n\n({instr_part})"
                return RouteDecision(
                    intent=IntentType.ANSWER,
                    confidence=0.92,
                    reasoning="Follow-up on previous output.",
                    title="Follow-up",
                    summary=refined[:100],
                    body=refined,
                )

        if raw_text.lower().startswith("user instruction:"):
            sections = raw_text.split("\n\n")
            instr_line = re.sub(r"^user instruction:\s*", "", sections[0], flags=re.I).strip()
            ctx_payload = "\n\n".join(sections[1:]).strip()
            ctx_clean = re.sub(
                r"^\[Available Clipboard Context[^\]]*\]:\s*",
                "",
                ctx_payload,
                flags=re.I | re.M,
            ).strip() or ocr_text

            if _GMAIL_RE.search(instr_line):
                recipient = extract_first_email(f"{instr_line}\n{ctx_clean}")
                draft_body = ctx_clean or instr_line
                return RouteDecision(
                    intent=IntentType.GMAIL_COMPOSE,
                    confidence=0.92,
                    reasoning="Offline fallback Gmail compose.",
                    title="Following up",
                    summary=draft_body[:120],
                    body=draft_body,
                    recipient=recipient,
                )

            if _TODO_RE.search(instr_line):
                task_seed = re.sub(
                    r"^(?:please\s+)?(?:todo:?|to-do:?|action item:?|remind me(?:\s+to|\s+about)?|don't forget to|task:)\s*",
                    "",
                    instr_line,
                    flags=re.I,
                ).strip(" .:-")
                source_for_due = f"{instr_line}\n{ctx_clean}".strip()
                due_match = _DUE_PHRASE_RE.search(source_for_due)
                due_val = due_match.group(1).strip() if due_match else ""
                final_title = task_seed or (ctx_clean.splitlines()[0][:84] if ctx_clean else "Reminder")
                return RouteDecision(
                    intent=IntentType.TODO_TASK,
                    confidence=0.92,
                    reasoning="Explicit user instruction requested a reminder.",
                    title=final_title[:90],
                    summary=(ctx_clean or instr_line)[:160],
                    due_date=due_val,
                )

            if _CALENDAR_RE.search(instr_line):
                due_match = _DUE_PHRASE_RE.search(f"{instr_line}\n{ctx_clean}")
                return RouteDecision(
                    intent=IntentType.CALENDAR_EVENT,
                    confidence=0.90,
                    reasoning="User asked to schedule a calendar event.",
                    title=instr_line[:72],
                    summary=(ctx_clean or instr_line)[:140],
                    due_date=due_match.group(1).strip() if due_match else "",
                )

            if _REPLY_RE.search(instr_line):
                reply = f"Got it — following up on: {(ctx_clean or instr_line)[:120]}"
                return RouteDecision(
                    intent=IntentType.CHAT_REPLY,
                    confidence=0.90,
                    reasoning="User requested ready-to-paste text.",
                    title="Drafted Reply",
                    summary=reply[:100],
                    body=reply,
                )

            subject_target = ctx_clean or instr_line
            explanation = (
                f"Explanation ({event.snapshot.frontmost_app}):\n{subject_target[:1200]}"
                if ctx_clean
                else f"Answer: {instr_line}"
            )
            return RouteDecision(
                intent=IntentType.ANSWER,
                confidence=0.91,
                reasoning="User asked to explain, summarize, or search.",
                title="Explanation" if ctx_clean else "Answer",
                summary=subject_target[:120],
                body=explanation,
            )

        text = raw_text or ocr_text
        if not text and event.snapshot.image_path:
            return RouteDecision(
                intent=IntentType.ANSWER,
                confidence=0.85,
                reasoning="Screenshot analyzed in offline mode.",
                title="Screenshot",
                summary=f"Screenshot from {event.snapshot.frontmost_app}",
                body=f"Screenshot captured from {event.snapshot.frontmost_app}.",
            )

        if _CALENDAR_RE.search(text):
            clean_title = " ".join(text.split())[:72]
            due_match = _DUE_PHRASE_RE.search(text)
            return RouteDecision(
                intent=IntentType.CALENDAR_EVENT,
                confidence=0.85,
                reasoning="Contains scheduling/meeting phrasing.",
                title=clean_title,
                summary=clean_title,
                due_date=due_match.group(1).strip() if due_match else "",
            )

        if _TODO_RE.search(text):
            cleaned = re.sub(
                r"^(todo:?|to-do:?|action item:?|remind me(?:\s+to)?|don't forget to)\s*",
                "",
                " ".join(text.split()),
                flags=re.IGNORECASE,
            ).strip(" .")
            due_match = _DUE_PHRASE_RE.search(text)
            return RouteDecision(
                intent=IntentType.TODO_TASK,
                confidence=0.86,
                reasoning="Contains task/reminder phrasing.",
                title=cleaned[:90] or text[:90],
                summary=text[:140],
                due_date=due_match.group(1).strip() if due_match else "",
            )

        return RouteDecision(
            intent=IntentType.IGNORE,
            confidence=0.85,
            reasoning="General copied text with no explicit request.",
        )


class IntentRouter:
    def __init__(
        self,
        *,
        backend: RouterBackend,
        min_confidence: float = 0.75,
    ) -> None:
        self._backend = backend
        self._min_confidence = min_confidence

    @property
    def backend_name(self) -> str:
        return self._backend.name

    def route(
        self,
        event: EnrichedEvent,
        *,
        on_stream_preview: StreamPreviewCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RouteDecision:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        extra_kwargs: dict[str, Any] = {}
        if on_stream_preview is not None:
            extra_kwargs["on_stream_preview"] = on_stream_preview
        if cancel_event is not None:
            extra_kwargs["cancel_event"] = cancel_event

        if extra_kwargs:
            try:
                decision = self._backend.classify(event, **extra_kwargs)  # type: ignore[call-arg]
            except TypeError:
                if on_stream_preview is not None:
                    try:
                        decision = self._backend.classify(event, on_stream_preview=on_stream_preview)  # type: ignore[call-arg]
                    except TypeError:
                        decision = self._backend.classify(event)
                else:
                    decision = self._backend.classify(event)
        else:
            decision = self._backend.classify(event)
        if decision.intent != IntentType.IGNORE and decision.confidence < self._min_confidence:
            return RouteDecision(
                intent=IntentType.IGNORE,
                confidence=decision.confidence,
                reasoning=(
                    f"Downgraded {decision.intent.value} ({decision.confidence:.2f} "
                    f"below threshold {self._min_confidence:.2f}): {decision.reasoning}"
                ),
            )
        return decision

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        fn = getattr(self._backend, "generate_text", None)
        if not callable(fn):
            return ""
        return str(
            fn(
                system_prompt,
                user_prompt,
                json_mode=json_mode,
                cancel_event=cancel_event,
            )
            or ""
        )
