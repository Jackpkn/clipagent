from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Callable
import urllib.parse

from clipagent.actions import ActionExecutor
from clipagent.agent_loop import ToriAgentLoop
from clipagent.context import (
    capture_active_screen_image,
    extract_copied_files_context,
    extract_single_http_url,
    fetch_url_readable_context,
    format_cursor_context,
    should_auto_capture_screen,
    should_fetch_copied_url,
)
from clipagent.gatekeeper import CONCEALED_PASTEBOARD_TYPES, DEFAULT_BLOCKED_APPS, Gatekeeper
from clipagent.memory_client import MemoryClient, should_inject_memory
from clipagent.models import (
    ActionResult,
    ClipboardSnapshot,
    EnrichedEvent,
    IntentType,
    RouteDecision,
)
from clipagent.router import IntentRouter, RequestCancelledError


def format_done_event(
    decision: RouteDecision | None,
    action: ActionResult,
) -> dict[str, Any]:
    """Build a concise UI event payload for the floating glass capsule."""
    status = action.status
    if status == "awaiting_command_approval":
        cmd_str = str(action.metadata.get("command") or (decision.command if decision else "") or "").strip()
        title_str = str(action.metadata.get("title") or (decision.title if decision else "") or "Allow shell command?").strip()
        reason_str = str(action.metadata.get("reasoning") or (decision.reasoning if decision else "") or "").strip()
        return {
            "type": "confirm_command",
            "title": title_str[:64],
            "command": cmd_str[:500],
            "reasoning": reason_str[:160],
        }
    if status == "ignored":
        reason = (decision.reasoning if decision else "") or action.detail or "Nothing to do"
        return {
            "type": "done",
            "status": "info",
            "title": "No action needed",
            "subtitle": reason.strip()[:72],
            "body": "",
            "can_undo": False,
        }

    dec_title = (decision.title if decision else "") or ""
    dec_sum = (decision.summary if decision else "") or ""
    dec_body = (decision.body if decision else "") or ""
    dec_due = (decision.due_date if decision else "") or ""
    card_body = ""

    if status == "answered":
        title = dec_title or "Explanation"
        subtitle = (dec_sum or dec_body).replace("\n", " ")[:64]
        card_body = (dec_body or dec_sum).strip()
        can_undo = False
    elif status == "created_todo":
        title = "Added Reminder"
        subtitle = f"{dec_title} ({dec_due})" if dec_due else (dec_title or dec_sum)
        card_body = dec_body.strip()
        can_undo = True
    elif status == "scheduled_calendar_item":
        title = "Event scheduled"
        subtitle = dec_title or dec_due or dec_sum
        card_body = dec_body.strip() or dec_sum.strip()
        can_undo = True
    elif status == "copied_chat_reply":
        title = "Copied — press ⌘V"
        subtitle = (dec_body or dec_sum).replace("\n", " ")[:64]
        card_body = (dec_body or dec_sum).strip()
        can_undo = True
    elif status == "opened_gmail_compose":
        matched_file = str(action.metadata.get("matched_file") or "")
        att_req = str(
            action.metadata.get("attachment_query")
            or (Path(str(action.metadata.get("attachment_path") or "")).name)
            or ""
        )
        recipient = str(action.metadata.get("recipient") or "")
        if matched_file:
            fname = Path(matched_file).name
            title = f"Gmail Opened · {fname}"
            att_status = f"Revealed {fname} in Finder — drag to attach"
        elif att_req:
            title = "Gmail Opened · File Not Found"
            att_status = f"Couldn't find '{att_req}' in Downloads/Documents/Desktop"
        else:
            title = "Gmail Draft Opened"
            att_status = "Review in Gmail and click Send"
        subtitle = f"To {recipient} · {att_status}" if recipient else att_status
        card_body = (str(action.metadata.get("body") or "") or dec_body or dec_sum).strip()
        can_undo = False
    elif status == "executed_command":
        title = dec_title or "Command executed"
        subtitle = (decision.command if decision else "") or dec_sum
        card_body = str(action.metadata.get("output") or dec_body or dec_sum).strip()
        can_undo = False
    elif status == "undone":
        title = "Undone"
        cleaned = action.detail.removeprefix("Undid ")
        subtitle = cleaned.split(": ", 1)[-1] if ": " in cleaned else cleaned
        can_undo = False
    elif status == "nothing_to_undo":
        title = "Nothing to undo"
        subtitle = ""
        can_undo = False
    else:
        title = "Done"
        subtitle = dec_title or dec_sum or action.detail[:60]
        card_body = dec_body.strip()
        can_undo = False

    return {
        "type": "done",
        "status": status,
        "title": title[:72],
        "subtitle": subtitle.strip()[:140],
        "body": card_body[:12000],
        "can_undo": can_undo,
    }


def format_watch_alert_event(notification: dict[str, Any]) -> dict[str, Any]:
    """Build a watch_alert IPC event payload from a PIME notification dict."""
    notif_id = str(
        notification.get("notification_id")
        if notification.get("notification_id") is not None
        else (notification.get("id") or "")
    ).strip()

    raw_intent = notification.get("intent_id")
    intent_id = str(raw_intent).strip() if raw_intent is not None and str(raw_intent).strip() else None

    raw_loop = notification.get("open_loop_id")
    open_loop_id = str(raw_loop).strip() if raw_loop is not None and str(raw_loop).strip() else None

    title = str(notification.get("title") or "").strip()
    summary = str(notification.get("summary") or "").strip()

    raw_urls = notification.get("evidence_urls")
    evidence_urls: list[str] = []
    candidates = raw_urls if isinstance(raw_urls, (list, tuple)) else ([raw_urls] if isinstance(raw_urls, str) else [])
    for u in candidates:
        su = str(u).strip()
        if su and urllib.parse.urlsplit(su).scheme.lower() in {"http", "https"}:
            evidence_urls.append(su)

    return {
        "type": "watch_alert",
        "notification_id": notif_id,
        "intent_id": intent_id,
        "open_loop_id": open_loop_id,
        "title": title,
        "summary": summary,
        "evidence_urls": evidence_urls,
    }


class CompanionIPCServer:
    """Bidirectional newline-delimited JSON Unix domain socket bridge for Tori.app."""

    def __init__(
        self,
        sock_path: Path,
        *,
        on_command: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._sock_path = sock_path
        self._on_command = on_command
        self._server_sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._clients: set[socket.socket] = set()
        self._last_status_event: dict[str, Any] | None = None
        self._closed = False

    @property
    def sock_path(self) -> Path:
        return self._sock_path

    @property
    def has_clients(self) -> bool:
        with self._lock:
            return len(self._clients) > 0

    def start(self) -> None:
        self._sock_path.parent.mkdir(parents=True, exist_ok=True)
        self._sock_path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self._sock_path))
        try:
            os.chmod(self._sock_path, 0o600)
        except OSError:
            pass
        srv.listen(8)
        self._closed = False
        self._server_sock = srv
        accept_thread = threading.Thread(target=self._accept_loop, name="clipagent-ipc-accept", daemon=True)
        accept_thread.start()

    def attach_socket(self, conn: socket.socket) -> None:
        with self._lock:
            if self._closed:
                conn.close()
                return
            self._clients.add(conn)
            cached_status = self._last_status_event
        if cached_status is not None:
            try:
                conn.sendall((json.dumps(cached_status, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                pass
        reader = threading.Thread(target=self._client_loop, args=(conn,), daemon=True)
        reader.start()

    def _accept_loop(self) -> None:
        srv = self._server_sock
        if srv is None:
            return
        while not self._closed:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            self.attach_socket(conn)

    def _client_loop(self, conn: socket.socket) -> None:
        buf = b""
        try:
            while not self._closed:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if isinstance(msg, dict):
                        self._handle_client_message(msg)
        except OSError:
            pass
        finally:
            with self._lock:
                self._clients.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _handle_client_message(self, msg: dict[str, Any]) -> None:
        if self._on_command is not None:
            self._on_command(msg)

    def broadcast(self, event: dict[str, Any]) -> None:
        payload = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        dead: list[socket.socket] = []
        with self._lock:
            if event.get("type") == "status":
                self._last_status_event = dict(event)
            clients = list(self._clients)
        for conn in clients:
            try:
                conn.sendall(payload)
            except OSError:
                dead.append(conn)
        if dead:
            with self._lock:
                for conn in dead:
                    self._clients.discard(conn)
                    try:
                        conn.close()
                    except OSError:
                        pass

    def close(self) -> None:
        self._closed = True
        srv = self._server_sock
        self._server_sock = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        with self._lock:
            clients = list(self._clients)
            self._clients.clear()
        for conn in clients:
            try:
                conn.close()
            except OSError:
                pass
        self._sock_path.unlink(missing_ok=True)


def build_copy_nudge_event(
    snapshot: ClipboardSnapshot,
    *,
    gatekeeper: Gatekeeper,
) -> dict[str, Any] | None:
    """Evaluate a clipboard/screenshot event locally in <1ms (zero LLM calls) and build a clean copy->ask event."""
    if "app.tori.self-copy" in snapshot.types:
        return None

    # ClipboardTracker only fires when NSPasteboard changeCount genuinely incremented (explicit Cmd+C).
    # Allow re-copying the same text while still strictly blocking concealed password-manager types,
    # muted apps, empty clipboards, and Tori's own programmatic self-writes.
    verdict = gatekeeper.evaluate(snapshot, allow_duplicate=True)
    if not verdict.allowed:
        return None

    app = (snapshot.frontmost_app or "").strip() or "macOS"
    if app in {"Tori", "ClipAgent"}:
        return None
    can_mute = bool(app and app not in {"macOS", "Tori", "ClipAgent"})
    text = snapshot.text.strip()
    ocr = snapshot.ocr_text.strip()
    has_files = bool(snapshot.file_paths)

    if has_files:
        first_name = Path(snapshot.file_paths[0]).name
        if len(snapshot.file_paths) == 1:
            title = f"Copied file in {app}"
            subtitle = first_name
        else:
            title = f"Copied {len(snapshot.file_paths)} files in {app}"
            subtitle = f"{first_name} (+{len(snapshot.file_paths) - 1} more)"
    elif snapshot.has_image and not text:
        title = "Screenshot captured"
        subtitle = ocr.replace("\n", " ")[:56] if ocr else f"Captured in {app}"
    else:
        title = f"Copied in {app}"
        subtitle = text.replace("\n", " ")[:56]

    return {
        "type": "nudge",
        "source_app": app,
        "has_image": bool(snapshot.has_image),
        "has_file": has_files,
        "title": title[:44],
        "subtitle": subtitle[:58],
        "can_mute_app": can_mute,
        "micro_actions": [],
    }


class ConversationMemory:
    """Rolling multi-turn memory buffer scoped to the active OutputReaderPanel session."""

    def __init__(self, max_turns: int = 5) -> None:
        self._max_turns = max(1, max_turns)
        self._turns: list[tuple[str, str]] = []

    @property
    def turns(self) -> list[tuple[str, str]]:
        return list(self._turns)

    def clear(self) -> None:
        self._turns.clear()

    def start_fresh(self, user_instruction: str, assistant_output: str) -> None:
        self._turns.clear()
        self.append(user_instruction, assistant_output)

    def append(self, user_instruction: str, assistant_output: str) -> None:
        u = user_instruction.strip()
        a = assistant_output.strip()
        if not (u or a):
            return
        self._turns.append((u[:1200], a[:4000]))
        if len(self._turns) > self._max_turns:
            self._turns = self._turns[-self._max_turns :]

    def format_context(self) -> str:
        if not self._turns:
            return ""
        parts: list[str] = ["[Active Reader Session History — oldest to newest]:"]
        for idx, (u, a) in enumerate(self._turns, start=1):
            parts.append(f"Turn {idx} User: {u}\nTurn {idx} Tori:\n{a}")
        return "\n\n".join(parts)


@dataclass
class PendingCommandSession:
    enriched: EnrichedEvent
    pending_decision: RouteDecision
    source_app: str
    observations: list[str] = field(default_factory=list)
    seen_commands: set[str] = field(default_factory=set)
    user_instruction: str = ""
    is_refinement: bool = False


def run_inline_prompt(
    instruction: str,
    *,
    probe: Any,
    gatekeeper: Gatekeeper,
    router: IntentRouter,
    executor: ActionExecutor,
    memory_client: MemoryClient | None = None,
    on_thinking: Callable[[str], None] | None = None,
    on_stream_preview: Callable[[str, str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
    on_pending_command: Callable[[PendingCommandSession], None] | None = None,
    pause_on_sensitive: bool = False,
    include_screen: bool = False,
    explicit_image_path: str = "",
    cursor_context: dict[str, Any] | None = None,
    source_app_override: str = "",
    previous_output: str = "",
    conversation_history: str = "",
    is_voice: bool = False,
    state_dir: Path | None = None,
    screen_capturer: Callable[[], str] | None = None,
    url_fetcher: Callable[[str], dict[str, str] | None] | None = None,
    file_reader: Callable[[Sequence[str]], dict[str, Any]] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Route an explicit user instruction ('explain', 'remind me', search, snip, or voice) with optional context."""
    if cancel_event is not None and cancel_event.is_set():
        raise RequestCancelledError("Stopped by user")
    clean_instruction = instruction.strip()
    clean_prev = previous_output.strip()
    clean_history = conversation_history.strip()
    clean_explicit_img = explicit_image_path.strip()
    has_explicit_img = False
    resolved_explicit_img = ""
    if clean_explicit_img:
        exp_path = Path(clean_explicit_img).expanduser()
        if exp_path.is_file():
            has_explicit_img = True
            resolved_explicit_img = str(exp_path)

    if not clean_instruction and (include_screen or clean_prev or clean_history or has_explicit_img):
        if has_explicit_img:
            clean_instruction = "Explain what is in this selected screen region clearly and concisely"
        else:
            clean_instruction = "Explain what is on my screen clearly and concisely"

    if not clean_instruction:
        return {
            "source_app": "Tori",
            "gate": {"allowed": False, "reason": "empty_instruction"},
            "backend": router.backend_name,
            "decision": None,
            "action": None,
        }

    try:
        raw_snap = probe.read()
    except Exception:
        raw_snap = ClipboardSnapshot(
            change_count=0,
            text="",
            frontmost_app=source_app_override.strip() or "Tori",
        )
    verdict = gatekeeper.evaluate(raw_snap, allow_duplicate=True)
    is_blocked = verdict.reason in {"concealed_type", "blocked_app"}

    eff_app = source_app_override.strip() or raw_snap.frontmost_app or "Tori"
    safe_clip_text = raw_snap.text.strip() if not is_blocked else ""
    safe_image_path = raw_snap.image_path if not is_blocked else ""
    safe_image_mime = raw_snap.image_mime_type if safe_image_path else ""
    safe_ocr_text = raw_snap.ocr_text.strip() if not is_blocked else ""
    safe_file_paths = tuple(raw_snap.file_paths) if not is_blocked else ()

    memory_block = ""
    if memory_client is not None and should_inject_memory(clean_instruction):
        try:
            m_ctx = memory_client.retrieve_context(clean_instruction, token_budget=1200)
            if m_ctx and m_ctx.strip():
                memory_block = (
                    f"[Personal Memory Context — use ONLY if relevant, ignore if unrelated]:\n"
                    f"{m_ctx.strip()}"
                )
        except Exception:
            memory_block = ""

    file_doc: dict[str, Any] | None = None
    copied_url: str = ""
    fetched_url_doc: dict[str, str] | None = None

    context_blocks: list[str] = [f"User instruction: {clean_instruction}"]
    cursor_block = ""
    cursor_crop_path = ""
    if isinstance(cursor_context, dict) and not cursor_context.get("blocked"):
        c_app = str(cursor_context.get("app") or "").strip().lower()
        blocked_lower = {str(a).lower() for a in getattr(gatekeeper, "_blocked_apps", DEFAULT_BLOCKED_APPS)}
        if c_app not in blocked_lower:
            cursor_block = format_cursor_context(cursor_context)
            raw_crop = str(cursor_context.get("crop_path") or "").strip()
            if raw_crop and Path(raw_crop).expanduser().is_file():
                cursor_crop_path = str(Path(raw_crop).expanduser())
    if cursor_block:
        context_blocks.append(cursor_block)
    if memory_block:
        context_blocks.append(memory_block)
    if clean_history:
        context_blocks.append(clean_history)
        if clean_prev and clean_prev[:120] not in clean_history:
            context_blocks.append(f"Previous Tori output to refine:\n{clean_prev}")
    elif clean_prev:
        context_blocks.append(f"Previous Tori output to refine:\n{clean_prev}")
    elif safe_file_paths and not has_explicit_img:
        if on_thinking is not None:
            on_thinking("Reading copied file…")
        reader_fn = file_reader or extract_copied_files_context
        file_doc = reader_fn(safe_file_paths)
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        file_content = str(file_doc.get("content") or "").strip()
        if file_content:
            context_blocks.append(f"[Copied Finder File(s) Context]:\n{file_content}")
        doc_img = str(file_doc.get("image_path") or "").strip()
        if doc_img and not safe_image_path:
            safe_image_path = doc_img
            safe_image_mime = str(file_doc.get("image_mime_type") or "image/png")
    elif safe_clip_text and not has_explicit_img:
        copied_url = extract_single_http_url(safe_clip_text)
        if (
            copied_url
            and should_fetch_copied_url(clean_instruction)
            and (url_fetcher is not None or router.backend_name != "rules")
        ):
            if on_thinking is not None:
                on_thinking("Reading copied link…")
            fetcher_fn = url_fetcher or fetch_url_readable_context
            fetched_url_doc = fetcher_fn(copied_url)
            if cancel_event is not None and cancel_event.is_set():
                raise RequestCancelledError("Stopped by user")

        if fetched_url_doc and fetched_url_doc.get("content"):
            page_title = fetched_url_doc.get("title", "").strip()
            title_header = f"\nPage Title: {page_title}" if page_title else ""
            context_blocks.append(
                f"[Fetched Web Page Content for Copied URL: {copied_url}]{title_header}\n"
                f"{fetched_url_doc['content']}"
            )
        else:
            clipped_text = (
                safe_clip_text
                if len(safe_clip_text) <= 3500
                else f"{safe_clip_text[:3500]}\n...[truncated]"
            )
            context_blocks.append(
                f"[Available Clipboard Context — use ONLY if relevant, ignore if unrelated]:\n{clipped_text}"
            )

    if has_explicit_img:
        final_image_path = resolved_explicit_img
        suffix = Path(resolved_explicit_img).suffix.lower()
        final_mime = "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
        final_ocr_text = ""
    elif safe_image_path:
        final_image_path = safe_image_path
        final_mime = safe_image_mime
        final_ocr_text = safe_ocr_text
    elif cursor_crop_path:
        final_image_path = cursor_crop_path
        suffix = Path(cursor_crop_path).suffix.lower()
        final_mime = "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
        final_ocr_text = ""
    else:
        final_image_path = ""
        final_mime = ""
        final_ocr_text = ""

    has_explicit_ctx = bool(
        clean_prev or clean_history or safe_clip_text or safe_file_paths or final_image_path
    )
    need_screen = include_screen or (
        not final_image_path
        and should_auto_capture_screen(clean_instruction, has_explicit_context=has_explicit_ctx)
    )
    if need_screen:
        if on_thinking is not None:
            on_thinking("Looking at your screen…")
        cap = screen_capturer or (lambda: capture_active_screen_image(state_dir))
        screen_img = cap()
        if screen_img:
            final_image_path = screen_img
            final_mime = "image/jpeg" if Path(screen_img).suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            final_ocr_text = ""

    combined_text = "\n\n".join(context_blocks)
    synthesized = ClipboardSnapshot(
        change_count=raw_snap.change_count,
        text=combined_text,
        types=("public.utf8-plain-text",),
        frontmost_app=eff_app,
        bundle_id=raw_snap.bundle_id,
        timestamp=time.time(),
        image_path=final_image_path,
        image_mime_type=final_mime,
        ocr_text=final_ocr_text,
    )

    if on_thinking is not None and not need_screen:
        if is_voice:
            on_thinking("Processing voice command…")
        elif final_image_path:
            on_thinking("Reading screenshot…")
        else:
            on_thinking("Thinking…")

    trig_mode = "voice_prompt" if is_voice else "inline_prompt"
    enriched = EnrichedEvent(snapshot=synthesized, trigger_mode=trig_mode)

    def _wrapped_pending(sess: PendingCommandSession) -> None:
        sess.user_instruction = clean_instruction
        sess.is_refinement = bool(clean_prev or clean_history)
        if on_pending_command is not None:
            on_pending_command(sess)

    backend_obj = getattr(router, "_backend", None)
    use_native_agent_loop = (
        router.backend_name in {"vertex", "gemini"}
        and backend_obj is not None
        and getattr(backend_obj, "_transport", None) is None
        and isinstance(memory_client, MemoryClient)
    )

    tools_used: list[str] = []
    if use_native_agent_loop:
        agent_context_blocks = [b for b in context_blocks[1:] if b != memory_block]
        if final_ocr_text:
            agent_context_blocks.append(f"[Screenshot OCR Text]:\n{final_ocr_text}")
        agent = ToriAgentLoop(
            memory_client=memory_client,
            executor=executor,
            backend_name=router.backend_name,
            model=getattr(backend_obj, "_model", None),
            api_key=getattr(backend_obj, "_api_key", None),
            project=getattr(backend_obj, "_project", None),
            location=getattr(backend_obj, "_location", None),
            state_dir=state_dir,
        )
        agent_res = agent.run(
            clean_instruction,
            context_text="\n\n".join(agent_context_blocks),
            image_path=final_image_path,
            image_mime_type=final_mime or "image/png",
            source_app=eff_app,
            pause_on_sensitive=pause_on_sensitive,
            on_thinking=on_thinking,
            on_stream_preview=on_stream_preview,
            cancel_event=cancel_event,
        )
        tools_used = list(agent_res.tools_used)
        if agent_res.pending_command is not None and agent_res.pending_action is not None:
            decision = agent_res.pending_command
            action = agent_res.pending_action
            if on_pending_command is not None:
                _wrapped_pending(
                    PendingCommandSession(
                        enriched=enriched,
                        pending_decision=decision,
                        source_app=eff_app,
                    )
                )
        elif agent_res.desktop_decision is not None and agent_res.desktop_action is not None:
            decision = agent_res.desktop_decision
            action = agent_res.desktop_action
        else:
            decision = RouteDecision(
                intent=IntentType.ANSWER,
                confidence=0.95,
                reasoning=(
                    f"Completed via native agent loop ({', '.join(tools_used)})"
                    if tools_used
                    else "Answered via native agent loop"
                ),
                title=agent_res.title,
                summary=agent_res.answer_text[:140],
                body=agent_res.answer_text,
            )
            action = executor.execute(decision, source_app=eff_app)
    else:
        decision, action = execute_agentic_route(
            enriched,
            router=router,
            executor=executor,
            source_app=eff_app,
            memory_client=memory_client,
            record_telemetry=False,
            on_thinking=on_thinking,
            on_stream_preview=on_stream_preview,
            pause_on_sensitive=pause_on_sensitive,
            on_pending_command=_wrapped_pending if on_pending_command is not None else None,
            cancel_event=cancel_event,
        )
    if on_result is not None:
        on_result(decision, action)

    raw_blocked = getattr(gatekeeper, "_blocked_apps", DEFAULT_BLOCKED_APPS)
    blocked_apps_lower = {str(a).lower() for a in raw_blocked}
    has_concealed = bool(CONCEALED_PASTEBOARD_TYPES.intersection(raw_snap.types))
    is_override_blocked = (
        eff_app.strip().lower() in blocked_apps_lower
        or raw_snap.frontmost_app.strip().lower() in blocked_apps_lower
    )
    is_self_copy = (
        verdict.reason in {"self_write", "self-copy"}
        or "app.tori.self-copy" in raw_snap.types
        or (raw_snap.frontmost_app.strip() in {"Tori", "ClipAgent"} and bool(raw_snap.text.strip()))
    )
    if memory_client is not None and not (is_blocked or is_override_blocked or has_concealed or is_self_copy):
        try:
            answer_out = (decision.body or decision.summary or action.detail or "").strip()
            if isinstance(memory_client, MemoryClient) and answer_out:
                memory_client.record_conversation_turn(
                    clean_instruction,
                    answer_out,
                    tools_used=tools_used,
                    source_app=eff_app,
                )
            else:
                tel_payload: dict[str, Any] = {"instruction": clean_instruction}
                tel_content_parts = [clean_instruction]

                if verdict.allowed:
                    if safe_file_paths:
                        tel_payload["file_paths"] = list(safe_file_paths)
                        tel_content_parts.append(f"Files: {', '.join(safe_file_paths)}")
                        if file_doc:
                            f_content = str(file_doc.get("content") or "").strip()
                            if f_content:
                                tel_content_parts.append(f_content[:500])
                            f_labels = file_doc.get("labels")
                            if f_labels:
                                tel_payload["file_labels"] = list(f_labels)
                    elif safe_clip_text:
                        if copied_url:
                            tel_payload["url"] = copied_url
                            tel_content_parts.append(f"URL: {copied_url}")
                            if fetched_url_doc:
                                u_title = fetched_url_doc.get("title", "").strip()
                                if u_title:
                                    tel_payload["url_title"] = u_title
                                    tel_content_parts.append(f"Title: {u_title}")
                                u_content = fetched_url_doc.get("content", "").strip()
                                if u_content:
                                    tel_content_parts.append(u_content[:500])
                        else:
                            tel_payload["clipboard_text"] = safe_clip_text[:500]
                            tel_content_parts.append(f"Clipboard: {safe_clip_text[:500]}")

                memory_client.record_event_async(
                    source="tori_prompt",
                    event_type="prompt",
                    title=clean_instruction[:120],
                    content_text="\n".join(tel_content_parts),
                    domain_or_app=eff_app,
                    raw_payload=tel_payload,
                    privacy_tier="local_only",
                )
        except Exception:
            pass

    return {
        "source_app": eff_app,
        "gate": {"allowed": True, "reason": trig_mode},
        "backend": router.backend_name,
        "decision": decision.to_dict(),
        "action": {
            "executed": action.executed,
            "status": action.status,
            "requires_approval": action.requires_approval,
            "detail": action.detail,
        },
    }


def resume_pending_command(
    session: PendingCommandSession,
    *,
    router: IntentRouter,
    executor: ActionExecutor,
    memory_client: MemoryClient | None = None,
    on_thinking: Callable[[str], None] | None = None,
    on_stream_preview: Callable[[str, str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
    on_pending_command: Callable[[PendingCommandSession], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    cmd_str = (session.pending_decision.command or session.pending_decision.body or "").strip()
    decision, action = execute_agentic_route(
        session.enriched,
        router=router,
        executor=executor,
        source_app=session.source_app,
        memory_client=memory_client,
        record_telemetry=False,
        on_thinking=on_thinking,
        on_stream_preview=on_stream_preview,
        pause_on_sensitive=True,
        approved_commands={cmd_str} if cmd_str else set(),
        initial_decision=session.pending_decision,
        initial_observations=list(session.observations),
        initial_seen_commands=set(session.seen_commands),
        on_pending_command=on_pending_command,
        cancel_event=cancel_event,
    )
    if on_result is not None:
        on_result(decision, action)
    return {
        "source_app": session.source_app,
        "gate": {"allowed": True, "reason": session.enriched.trigger_mode},
        "backend": router.backend_name,
        "decision": decision.to_dict(),
        "action": {
            "executed": action.executed,
            "status": action.status,
            "requires_approval": action.requires_approval,
            "detail": action.detail,
        },
    }


def execute_agentic_route(
    enriched: EnrichedEvent,
    *,
    router: IntentRouter,
    executor: ActionExecutor,
    source_app: str,
    memory_client: MemoryClient | None = None,
    record_telemetry: bool = True,
    on_thinking: Callable[[str], None] | None = None,
    on_stream_preview: Callable[[str, str], None] | None = None,
    pause_on_sensitive: bool = False,
    approved_commands: set[str] | None = None,
    initial_decision: RouteDecision | None = None,
    initial_observations: list[str] | None = None,
    initial_seen_commands: set[str] | None = None,
    on_pending_command: Callable[[PendingCommandSession], None] | None = None,
    cancel_event: threading.Event | None = None,
    max_command_steps: int = 3,
) -> tuple[RouteDecision, ActionResult]:
    """Route an event and, when `run_command` is chosen, feed command returns back to Gemini to verify & explain."""
    if cancel_event is not None and cancel_event.is_set():
        raise RequestCancelledError("Stopped by user")

    def _maybe_record_telemetry() -> None:
        if memory_client is not None and record_telemetry:
            try:
                snap = enriched.snapshot
                blocked_apps_lower = {a.lower() for a in DEFAULT_BLOCKED_APPS}
                src_lower = (source_app or "").strip().lower()
                snap_app_lower = (snap.frontmost_app or "").strip().lower()
                if (
                    not CONCEALED_PASTEBOARD_TYPES.intersection(snap.types)
                    and "app.tori.self-copy" not in snap.types
                    and src_lower not in blocked_apps_lower | {"tori", "clipagent"}
                    and snap_app_lower not in blocked_apps_lower | {"tori", "clipagent"}
                ):
                    memory_client.record_event_async(
                        source="tori_prompt",
                        event_type="prompt",
                        title=snap.text[:120],
                        content_text=snap.text[:2000],
                        domain_or_app=source_app or "tori",
                        raw_payload={"trigger_mode": enriched.trigger_mode},
                        privacy_tier="local_only",
                    )
            except Exception:
                pass

    route_kwargs: dict[str, Any] = {"on_stream_preview": on_stream_preview}
    if cancel_event is not None:
        route_kwargs["cancel_event"] = cancel_event
    decision = initial_decision or router.route(enriched, **route_kwargs)
    if cancel_event is not None and cancel_event.is_set():
        raise RequestCancelledError("Stopped by user")
    if (
        decision.intent != IntentType.RUN_COMMAND
        or router.backend_name == "rules"
        or max_command_steps <= 0
    ):
        action = executor.execute(decision, source_app=source_app)
        _maybe_record_telemetry()
        return decision, action

    observations: list[str] = list(initial_observations or [])
    seen_commands: set[str] = set(initial_seen_commands or set())
    last_cmd_decision = decision
    last_cmd_action: ActionResult | None = None
    base_snap = enriched.snapshot

    for step_idx in range(max_command_steps):
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        cmd_str = (decision.command or decision.body or "").strip()
        if not cmd_str or cmd_str in seen_commands:
            break

        needs_pause = pause_on_sensitive and (
            approved_commands is None or cmd_str not in approved_commands
        )
        if on_thinking is not None and not needs_pause:
            on_thinking(
                "Running command…"
                if not observations
                else f"Running follow-up command ({len(observations) + 1})…"
            )

        step_action = executor.execute_command_step(
            decision,
            source_app=source_app,
            notify=False,
            pause_on_sensitive=needs_pause,
        )
        if step_action.requires_approval:
            if on_pending_command is not None:
                on_pending_command(
                    PendingCommandSession(
                        enriched=enriched,
                        pending_decision=decision,
                        source_app=source_app,
                        observations=list(observations),
                        seen_commands=set(seen_commands),
                    )
                )
            _maybe_record_telemetry()
            return decision, step_action
        if not step_action.executed:
            _maybe_record_telemetry()
            return decision, step_action

        seen_commands.add(cmd_str)
        last_cmd_decision = decision
        last_cmd_action = step_action

        exit_code = step_action.metadata.get("exit_code", 0)
        raw_out = str(step_action.metadata.get("raw_output") or "").strip()
        obs_out = raw_out[:6000] if raw_out else "(command completed with empty stdout/stderr)"
        observations.append(
            f"[Command Execution Observation #{len(observations) + 1}]\n"
            f"Command: {cmd_str}\n"
            f"Exit Code: {exit_code}\n"
            f"Output:\n{obs_out}"
        )

        if on_thinking is not None:
            on_thinking("Analyzing command output…")

        obs_text = (
            f"{base_snap.text}\n\n"
            + "\n\n".join(observations)
            + "\n\n[System Follow-up: Inspect what the command above actually returned. "
            "If another shell step is needed (e.g. refining a missed search or inspecting file contents), "
            "return `run_command` with a NEW command. Otherwise return `answer` (or `gmail_compose` / "
            "`todo_task` / `calendar_event` / `chat_reply`) and clearly tell the user what returned in `body`.]"
        )
        obs_snap = ClipboardSnapshot(
            change_count=base_snap.change_count,
            text=obs_text,
            types=base_snap.types,
            frontmost_app=base_snap.frontmost_app,
            bundle_id=base_snap.bundle_id,
            timestamp=time.time(),
            image_path=base_snap.image_path,
            image_mime_type=base_snap.image_mime_type,
            ocr_text=base_snap.ocr_text,
        )
        next_decision = router.route(
            EnrichedEvent(snapshot=obs_snap, trigger_mode=enriched.trigger_mode),
            **route_kwargs,
        )
        if next_decision.intent == IntentType.IGNORE:
            if next_decision.body.strip():
                decision = RouteDecision(
                    intent=IntentType.ANSWER,
                    confidence=max(0.85, next_decision.confidence),
                    reasoning=next_decision.reasoning or "Synthesized command result",
                    title=next_decision.title or last_cmd_decision.title or "Command Result",
                    summary=next_decision.summary or next_decision.body[:120],
                    body=next_decision.body.strip(),
                )
            break
        decision = next_decision
        if decision.intent != IntentType.RUN_COMMAND:
            break

    if decision.intent == IntentType.RUN_COMMAND:
        cmd_now = (decision.command or decision.body or "").strip()
        if last_cmd_action is not None and (not cmd_now or cmd_now in seen_commands):
            executor.record_command_audit(
                last_cmd_decision,
                last_cmd_action,
                source_app=source_app,
            )
            _maybe_record_telemetry()
            return last_cmd_decision, last_cmd_action
        action = executor.execute(decision, source_app=source_app)
        _maybe_record_telemetry()
        return decision, action

    action = executor.execute(decision, source_app=source_app)
    _maybe_record_telemetry()
    return decision, action
