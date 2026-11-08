from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Protocol
import urllib.error
import urllib.parse
import urllib.request

from clipagent.models import EnrichedEvent, IntentType, RouteDecision

DEFAULT_GEMINI_MODEL = "gemini-4-argon"
DEFAULT_VERTEX_PROJECT = "aisre-509712"
DEFAULT_VERTEX_LOCATION = "global"

ROUTER_SYSTEM_PROMPT = """You are ClipAgent's fast multimodal intent router on macOS.
Classify the user's copied text or screenshot image (plus active app, personal style memory, and optional Screenpipe OCR context) into ONE JSON object:
{
  "intent": "email_draft" | "email_send" | "chat_reply" | "todo_task" | "calendar_event" | "issue_ticket" | "note" | "ignore",
  "confidence": 0.0 to 1.0,
  "reasoning": "one concise sentence",
  "title": "short task/event/issue/note title if applicable",
  "summary": "short human summary",
  "recipient": "email address or recipient name if email",
  "subject": "email subject line if email",
  "body": "clean drafted email, ready-to-paste chat reply, bug issue markdown, or note content",
  "due_date": "ISO date or human deadline/event time phrase if mentioned"
}
Rules:
- Prefer "ignore" for normal code functions, random prose, or non-actionable snippets.
- Use "issue_ticket" when the copy/screenshot is a crash stack trace, exception, runtime error, or bug report; write a clear issue title and markdown body with Error + Suspected Cause.
- Use "chat_reply" when a chat message from Slack/WhatsApp/Messages/Discord/Teams needs an in-place chat reply rather than a formal email; write the ready-to-paste reply in `body` matching User Style Memory.
- When Trigger Mode is "inline_prompt" and the user asks a question, requests a rewrite/translation/fix, or asks to summarize/explain a selection, dropped file, or screen image, use "chat_reply" and put the complete answer or rewritten text in `body` so the user can read or insert it directly.
- Prefer "email_draft" for messages needing an email follow-up; use "email_send" ONLY when explicitly instructed to send an email right now.
- For screenshots (event flyers, flight/meeting invites, invoices, action items), extract dates/titles into "calendar_event" or "todo_task".
- Use Screenpipe context to resolve ambiguous pronouns/emails ("him", "her").
Output ONLY valid JSON."""

_EMAIL_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_STACK_TRACE_RE = re.compile(
    r"(Traceback \(most recent call last\):|\b(?:TypeError|ValueError|KeyError|AttributeError|RuntimeError|ReferenceError|SyntaxError|NullPointerException|Segmentation fault|PANIC|UnhandledPromiseRejection)\b:?|^\s*at\s+\S+\s*\([^)]+:\d+:\d+\))",
    re.MULTILINE,
)
_CODE_SIGNAL_RE = re.compile(
    r"(^\s*(def |class |import |from \S+ import |function |const |let |SELECT |INSERT |\{|\}|#!/))|(;\s*$)|(->\s*\w+\s*:)",
    re.MULTILINE,
)
_CALENDAR_RE = re.compile(
    r"\b(schedule|meeting|calendar|call at|sync at|\d{1,2}\s*(?:am|pm)\b|30\s*min|15\s*min|zoom|meet invite)\b",
    re.IGNORECASE,
)
_EMAIL_TRIGGER_RE = re.compile(
    r"\b(email|mail|reply by email|follow up by email|send .* to|dear |regards,|sincerely,|subject:)\b",
    re.IGNORECASE,
)
_SEND_NOW_RE = re.compile(r"\b(send (?:this )?email now|send immediately)\b", re.IGNORECASE)
_TODO_RE = re.compile(
    r"\b(todo|to-do|action item|remind me to|don't forget to|need to|task:|deadline|by tomorrow|before (?:monday|tuesday|wednesday|thursday|friday|eod))\b",
    re.IGNORECASE,
)
_CHAT_APPS = frozenset({"Slack", "WhatsApp", "Messages", "Discord", "Telegram", "Microsoft Teams", "Teams"})
_CHAT_REPLY_CUE_RE = re.compile(
    r"(\?\s*$|\b(hey|hi|can you|could you|are you free|wdyt|thoughts on|quick question|let me know|lmk)\b)",
    re.IGNORECASE,
)


class RouterBackend(Protocol):
    name: str

    def classify(self, event: EnrichedEvent) -> RouteDecision: ...


def format_router_prompt(event: EnrichedEvent) -> str:
    parts = [
        f"Source App: {event.snapshot.frontmost_app}",
        f"Trigger Mode: {event.trigger_mode}",
    ]
    if event.profile_context:
        parts.append(f"User Style Memory:\n{event.profile_context}")
    if event.screen_context:
        parts.append(f"Recent Screenpipe Context:\n{event.screen_context}")
    if event.snapshot.image_path and not event.snapshot.text.strip():
        parts.append("Copied Content: [Clipboard Screenshot Image Attached]")
    else:
        parts.append(f"Copied Text:\n{event.snapshot.text}")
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


def extract_candidate_json_text(response_body: dict[str, Any]) -> str:
    parts = response_body["candidates"][0]["content"]["parts"]
    for part in reversed(parts):
        if not part.get("thought") and part.get("text"):
            return str(part["text"])
    return str(parts[-1]["text"])


def parse_route_decision(raw_json: str) -> RouteDecision:
    cleaned = _strip_json_fences(raw_json)
    data = json.loads(cleaned)
    raw_intent = str(data.get("intent") or "ignore").lower().strip()
    try:
        intent = IntentType(raw_intent)
    except ValueError:
        intent = IntentType.IGNORE

    confidence = float(data.get("confidence", 0.0))
    confidence = max(0.0, min(1.0, confidence))

    return RouteDecision(
        intent=intent,
        confidence=confidence,
        reasoning=str(data.get("reasoning") or ""),
        title=str(data.get("title") or ""),
        summary=str(data.get("summary") or ""),
        recipient=str(data.get("recipient") or ""),
        subject=str(data.get("subject") or ""),
        body=str(data.get("body") or ""),
        due_date=str(data.get("due_date") or ""),
    )


def has_vertex_adc_file(adc_path: Path | None = None) -> bool:
    target = adc_path or (Path.home() / ".config" / "gcloud" / "application_default_credentials.json")
    return target.is_file()


class VertexRouterBackend:
    """Routes text & screenshot clipboard events via Vertex AI (gemini-4-argon)."""

    name = "vertex"

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        project: str | None = None,
        location: str | None = None,
        thinking_level: str = "LOW",
        timeout: float = 45.0,
        max_retries: int = 2,
        retry_delay: float = 1.0,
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
        self._transport = transport
        self._cached_token: str = ""
        self._token_expires_at: float = 0.0

    def _generation_config(self) -> dict[str, Any]:
        gen_cfg: dict[str, Any] = {
            "responseMimeType": "application/json",
            "temperature": 0.1,
        }
        if "gemini-4" in self._model or "gemini-3" in self._model or "argon" in self._model:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": self._thinking_level}
        return gen_cfg

    def _build_request_body(self, prompt: str) -> bytes:
        return json.dumps(
            {
                "systemInstruction": {"parts": [{"text": ROUTER_SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": self._generation_config(),
            }
        ).encode("utf-8")

    def _build_event_request_body(self, event: EnrichedEvent) -> bytes:
        prompt = format_router_prompt(event)
        user_parts = _build_gemini_user_parts(event, prompt)
        return json.dumps(
            {
                "systemInstruction": {"parts": [{"text": ROUTER_SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": user_parts}],
                "generationConfig": self._generation_config(),
            }
        ).encode("utf-8")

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

    def _call_adc_endpoint(self, body_bytes: bytes) -> str:
        token = self._get_adc_access_token()
        host = (
            "https://aiplatform.googleapis.com"
            if self._location == "global"
            else f"https://{self._location}-aiplatform.googleapis.com"
        )
        url = (
            f"{host}/v1beta1/projects/{self._project}/locations/{self._location}"
            f"/publishers/google/models/{self._model}:generateContent"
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
            return extract_candidate_json_text(json.loads(resp.read().decode("utf-8")))

    def _call_express_endpoint(self, body_bytes: bytes) -> str:
        url = (
            f"https://aiplatform.googleapis.com/v1beta1/publishers/google/models/"
            f"{self._model}:generateContent?key={self._api_key}"
        )
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            return extract_candidate_json_text(json.loads(resp.read().decode("utf-8")))

    def _send_body_bytes(self, body_bytes: bytes) -> str:
        if has_vertex_adc_file():
            try:
                return self._call_adc_endpoint(body_bytes)
            except urllib.error.HTTPError:
                if self._api_key:
                    return self._call_express_endpoint(body_bytes)
                raise

        if self._api_key:
            return self._call_express_endpoint(body_bytes)

        raise RuntimeError(
            "Vertex AI requires either `gcloud auth application-default login` "
            "or a valid Vertex Express GEMINI_API_KEY."
        )

    def _default_transport(self, prompt: str, _model: str) -> str:
        return self._send_body_bytes(self._build_request_body(prompt))

    def classify(self, event: EnrichedEvent) -> RouteDecision:
        prompt = format_router_prompt(event)
        last_err: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                if self._transport is not None:
                    raw = self._transport(prompt, self._model)
                else:
                    raw = self._send_body_bytes(self._build_event_request_body(event))
                return parse_route_decision(raw)
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code not in {429, 500, 502, 503, 504} or attempt >= self._max_retries:
                    raise
            except (TimeoutError, urllib.error.URLError) as exc:
                last_err = exc
                if attempt >= self._max_retries:
                    raise
            if self._retry_delay > 0:
                time.sleep(self._retry_delay * (attempt + 1))
        assert last_err is not None
        raise last_err


class OllamaRouterBackend:
    name = "ollama"

    def __init__(
        self,
        *,
        model: str = "gemma4:26b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 12.0,
        transport: Callable[[str], str] | None = None,
    ) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def _default_transport(self, prompt: str) -> str:
        payload = json.dumps(
            {
                "model": self._model,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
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
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return body["choices"][0]["message"]["content"]

    def classify(self, event: EnrichedEvent) -> RouteDecision:
        prompt = format_router_prompt(event)
        call = self._transport or self._default_transport
        return parse_route_decision(call(prompt))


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

    def _send_event(self, event: EnrichedEvent, prompt: str) -> str:
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        if self._api_key.startswith("AQ."):
            vb = VertexRouterBackend(model=self._model, api_key=self._api_key)
            return vb._send_body_bytes(vb._build_event_request_body(event))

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
            body = json.loads(resp.read().decode("utf-8"))
        return extract_candidate_json_text(body)

    def classify(self, event: EnrichedEvent) -> RouteDecision:
        prompt = format_router_prompt(event)
        if self._transport is not None:
            return parse_route_decision(self._transport(prompt))
        return parse_route_decision(self._send_event(event, prompt))


class RuleBasedRouterBackend:
    """Fast local zero-dependency heuristic router for offline/demo triage."""

    name = "rules"

    def classify(self, event: EnrichedEvent) -> RouteDecision:
        text = event.snapshot.text.strip()
        if not text and event.snapshot.image_path:
            return RouteDecision(
                intent=IntentType.NOTE,
                confidence=0.82,
                reasoning="Clipboard screenshot captured in offline rules mode.",
                title="Clipboard Screenshot",
                summary=f"Screenshot from {event.snapshot.frontmost_app}",
                body=f"![Screenshot]({event.snapshot.image_path})",
            )

        combined = f"{text}\n{event.screen_context}".strip()

        # 1. Crash / exception stack traces -> GitHub / Linear issue ticket!
        if _STACK_TRACE_RE.search(text):
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            err_line = next(
                (ln for ln in reversed(lines) if "Error" in ln or "Exception" in ln or "PANIC" in ln or "fault" in ln),
                lines[-1] if lines else "Runtime Crash",
            )
            title = f"Fix {err_line[:72]}"
            md_body = (
                f"## Observed Error ({event.snapshot.frontmost_app})\n"
                f"```text\n{text[:1200]}\n```\n\n"
                "## Next Steps\n- Reproduce locally and add regression test."
            )
            return RouteDecision(
                intent=IntentType.ISSUE_TICKET,
                confidence=0.90,
                reasoning="Contains crash stack trace or runtime exception signature.",
                title=title,
                summary=err_line[:120],
                body=md_body,
            )

        # 2. Normal code snippets -> Ignore
        if event.snapshot.frontmost_app in {"Cursor", "Code", "Xcode", "Terminal", "iTerm2"} and _CODE_SIGNAL_RE.search(text):
            return RouteDecision(
                intent=IntentType.IGNORE,
                confidence=0.95,
                reasoning="Source code copied from developer tool.",
            )
        if _CODE_SIGNAL_RE.search(text):
            return RouteDecision(
                intent=IntentType.IGNORE,
                confidence=0.9,
                reasoning="Looks like code or structured syntax rather than a message.",
            )

        emails = _EMAIL_ADDRESS_RE.findall(combined)
        recipient = emails[0] if emails else ""

        # 3. Email draft / send
        if _EMAIL_TRIGGER_RE.search(text) or (recipient and any(w in text.lower() for w in ("send", "share", "reply", "forward", "please"))):
            intent = IntentType.EMAIL_SEND if _SEND_NOW_RE.search(text) else IntentType.EMAIL_DRAFT
            first_line = " ".join(text.splitlines()[0].split())
            subject_seed = re.sub(
                r"^(hi|hey|hello)\s+\w+[,!\s]*",
                "",
                first_line,
                flags=re.IGNORECASE,
            ).strip(" .,:;-")
            subject = (subject_seed[:60] or "Follow-up")
            greeting = f"Hi {recipient.split('@')[0].capitalize()}," if "@" in recipient else "Hi,"
            draft_body = (
                f"{greeting}\n\n"
                f"Following up on your message:\n> {first_line}\n\n"
                f"I'm on it and will share the update shortly.\n\nBest,"
            )
            return RouteDecision(
                intent=intent,
                confidence=0.88,
                reasoning="Message contains email cues or recipient address.",
                title=subject,
                summary=first_line[:100],
                recipient=recipient,
                subject=f"Re: {subject}" if not subject.lower().startswith("re:") else subject,
                body=draft_body,
            )

        # 4. Calendar scheduling
        if _CALENDAR_RE.search(text) and any(w in text.lower() for w in ("schedule", "meeting", "sync", "call", "invite")):
            clean_title = " ".join(text.split())[:72]
            return RouteDecision(
                intent=IntentType.CALENDAR_EVENT,
                confidence=0.84,
                reasoning="Contains scheduling/meeting phrasing.",
                title=clean_title,
                summary=clean_title,
            )

        # 5. To-Do / Reminder
        if _TODO_RE.search(text):
            cleaned = re.sub(
                r"^(todo:?|to-do:?|action item:?|remind me to|don't forget to)\s*",
                "",
                " ".join(text.split()),
                flags=re.IGNORECASE,
            ).strip(" .")
            return RouteDecision(
                intent=IntentType.TODO_TASK,
                confidence=0.86,
                reasoning="Contains explicit task/reminder phrasing.",
                title=cleaned[:90] or text[:90],
                summary=text[:140],
            )

        # 6. Instant Chat Reply (copy from Slack/WhatsApp/Messages -> ready-to-paste Cmd+V reply!)
        if event.snapshot.frontmost_app in _CHAT_APPS and _CHAT_REPLY_CUE_RE.search(text):
            reply = "Got it — checking on this right now and will get back to you shortly!"
            return RouteDecision(
                intent=IntentType.CHAT_REPLY,
                confidence=0.85,
                reasoning=f"Conversational message copied from {event.snapshot.frontmost_app}.",
                title="Quick Chat Reply",
                summary=text[:90],
                body=reply,
            )

        return RouteDecision(
            intent=IntentType.IGNORE,
            confidence=0.85,
            reasoning="General copied text with no clear email, chat, task, bug, or meeting intent.",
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

    def route(self, event: EnrichedEvent) -> RouteDecision:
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
