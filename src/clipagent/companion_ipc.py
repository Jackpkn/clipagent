from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Callable

from clipagent.actions import ActionExecutor
from clipagent.context import capture_active_screen_image, should_auto_capture_screen
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import (
    ActionResult,
    ClipboardSnapshot,
    EnrichedEvent,
    IntentType,
    RouteDecision,
)
from clipagent.router import IntentRouter


def format_done_event(
    decision: RouteDecision | None,
    action: ActionResult,
) -> dict[str, Any]:
    """Build a concise UI event payload for the floating glass capsule."""
    status = action.status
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
    """Evaluate a clipboard/screenshot event locally in <1ms (zero LLM calls) and build a clean ask-first prompt."""
    verdict = gatekeeper.evaluate(snapshot)
    if not verdict.allowed:
        return None

    app = (snapshot.frontmost_app or "").strip() or "macOS"
    if app in {"Tori", "ClipAgent"}:
        return None
    can_mute = bool(app and app not in {"macOS", "Tori", "ClipAgent"})
    text = snapshot.text.strip()
    ocr = snapshot.ocr_text.strip()

    if snapshot.has_image and not text:
        title = "Screenshot captured"
        subtitle = ocr.replace("\n", " ")[:56] if ocr else f"Captured in {app}"
    else:
        title = f"Copied in {app}"
        subtitle = text.replace("\n", " ")[:56]

    return {
        "type": "nudge",
        "source_app": app,
        "has_image": bool(snapshot.has_image),
        "title": title[:44],
        "subtitle": subtitle[:58],
        "can_mute_app": can_mute,
        "micro_actions": [
            {
                "id": "explain",
                "label": "Explain",
                "kind": "prompt",
                "instruction": "Explain this clearly and concisely",
            },
            {
                "id": "remind_me",
                "label": "Remind me",
                "kind": "prompt",
                "instruction": "Remind me",
            },
        ],
    }


def run_inline_prompt(
    instruction: str,
    *,
    probe: Any,
    gatekeeper: Gatekeeper,
    router: IntentRouter,
    executor: ActionExecutor,
    on_thinking: Callable[[str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
    include_screen: bool = False,
    source_app_override: str = "",
    previous_output: str = "",
    is_voice: bool = False,
    state_dir: Path | None = None,
    screen_capturer: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Route an explicit user instruction ('explain', 'remind me', search, or voice) with optional clipboard/screen."""
    clean_instruction = instruction.strip()
    clean_prev = previous_output.strip()
    if not clean_instruction and (include_screen or clean_prev):
        clean_instruction = "Explain what is on my screen clearly and concisely"

    if not clean_instruction:
        return {
            "source_app": "Tori",
            "gate": {"allowed": False, "reason": "empty_instruction"},
            "backend": router.backend_name,
            "decision": None,
            "action": None,
        }

    raw_snap = probe.read()
    verdict = gatekeeper.evaluate(raw_snap, allow_duplicate=True)
    is_blocked = verdict.reason in {"concealed_type", "blocked_app"}

    eff_app = source_app_override.strip() or raw_snap.frontmost_app or "Tori"
    safe_clip_text = raw_snap.text.strip() if not is_blocked else ""
    safe_image_path = raw_snap.image_path if not is_blocked else ""
    safe_ocr_text = raw_snap.ocr_text.strip() if not is_blocked else ""

    context_blocks: list[str] = [f"User instruction: {clean_instruction}"]
    if clean_prev:
        context_blocks.append(f"Previous Tori output to refine:\n{clean_prev}")
    elif safe_clip_text:
        context_blocks.append(
            f"[Available Clipboard Context — use ONLY if relevant, ignore if unrelated]:\n{safe_clip_text}"
        )

    final_image_path = safe_image_path
    final_mime = raw_snap.image_mime_type if final_image_path else ""
    final_ocr_text = safe_ocr_text if final_image_path else ""

    has_explicit_ctx = bool(clean_prev or safe_clip_text or final_image_path)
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
            final_mime = "image/png"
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
    decision = router.route(enriched)
    action = executor.execute(decision, source_app=eff_app)
    if on_result is not None:
        on_result(decision, action)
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
