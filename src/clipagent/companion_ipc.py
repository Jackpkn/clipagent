from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Callable
import uuid

from clipagent.actions import ActionExecutor, default_approval_gate
from clipagent.context import ScreenpipeContextStitcher
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ActionResult, ClipboardSnapshot, IntentType, RouteDecision
from clipagent.router import IntentRouter


def format_done_event(
    decision: RouteDecision | None,
    action: ActionResult,
) -> dict[str, Any]:
    """Build a concise, human-readable UI event payload for the floating glass capsule."""
    status = action.status
    if status == "cancelled_by_user":
        return {"type": "idle"}

    if status == "ignored":
        reason = (decision.reasoning if decision else "") or action.detail or "Click ✎ to tell ClipAgent what to do"
        return {
            "type": "done",
            "status": "info",
            "title": "No action needed",
            "subtitle": reason.strip()[:72],
            "can_undo": False,
        }

    dec_title = (decision.title if decision else "") or ""
    dec_subj = (decision.subject if decision else "") or ""
    dec_recip = (decision.recipient if decision else "") or ""
    dec_sum = (decision.summary if decision else "") or ""
    dec_body = (decision.body if decision else "") or ""
    dec_due = (decision.due_date if decision else "") or ""

    if status == "staged_email_draft":
        is_gmail = "Gmail" in action.detail or action.metadata.get("target") == "gmail"
        title = "Gmail opened" if is_gmail else "Draft ready"
        subtitle = dec_subj or dec_recip or dec_sum
        can_undo = True
    elif status == "sent_email":
        title = "Email sent"
        subtitle = dec_recip or dec_subj
        can_undo = False
    elif status == "scheduled_calendar_item":
        title = "Event scheduled"
        subtitle = dec_title or dec_due or dec_sum
        can_undo = True
    elif status == "created_issue_ticket":
        title = "Issue opened"
        subtitle = dec_title or dec_sum
        can_undo = True
    elif status == "copied_chat_reply":
        title = "Copied — press ⌘V"
        subtitle = (dec_body or dec_sum).replace("\n", " ")[:64]
        can_undo = True
    elif status == "created_todo":
        title = "Added Reminder"
        subtitle = dec_title or dec_sum
        can_undo = True
    elif status == "saved_note":
        title = "Saved Note"
        subtitle = dec_title or dec_sum[:60]
        can_undo = True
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
        subtitle = dec_title or dec_subj or dec_sum or action.detail[:60]
        can_undo = False

    return {
        "type": "done",
        "status": status,
        "title": title[:48],
        "subtitle": subtitle.strip()[:72],
        "can_undo": can_undo,
    }


def _approval_labels(decision: RouteDecision) -> tuple[str, str, str, str]:
    if decision.intent == IntentType.CALENDAR_EVENT:
        title = decision.title or decision.summary or "Schedule Event"
        subtitle = decision.due_date or decision.summary or "Calendar"
        return (title[:56], subtitle[:72], "Schedule", "")
    if decision.intent == IntentType.EMAIL_SEND:
        title = decision.subject or "Send Email"
        subtitle = f"To {decision.recipient}" if decision.recipient else (decision.summary or "Email")
        return (title[:56], subtitle[:72], "Send", "Draft")
    if decision.intent == IntentType.ISSUE_TICKET:
        title = decision.title or "Open Issue"
        subtitle = decision.summary or "Issue Tracker"
        return (title[:56], subtitle[:72], "Open", "")
    return (
        (decision.title or decision.summary or "Confirm Action")[:56],
        decision.reasoning[:72],
        "Approve",
        "",
    )


class CompanionIPCServer:
    """Bidirectional newline-delimited JSON Unix domain socket bridge for ClipAgent.app."""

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
        self._pending_approvals: dict[str, tuple[threading.Event, list[str]]] = {}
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
        """Attach an already-connected stream socket (used when Seatbelt blocks connect())."""
        with self._lock:
            if self._closed:
                conn.close()
                return
            self._clients.add(conn)
            cached_status = self._last_status_event
        if cached_status is not None:
            self._send_to_client(conn, cached_status)
        reader = threading.Thread(
            target=self._client_reader,
            args=(conn,),
            name="clipagent-ipc-client",
            daemon=True,
        )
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

    def _client_reader(self, conn: socket.socket) -> None:
        try:
            with conn.makefile("r", encoding="utf-8", errors="replace") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    msg_type = msg.get("type")
                    if msg_type == "approval_response":
                        req_id = str(msg.get("request_id") or "")
                        choice = str(msg.get("choice") or "cancel")
                        with self._lock:
                            pending = self._pending_approvals.get(req_id)
                        if pending is not None:
                            ev, slot = pending
                            slot[0] = choice
                            ev.set()
                    elif self._on_command is not None:
                        try:
                            self._on_command(msg)
                        except Exception:
                            pass
        except OSError:
            pass
        finally:
            self._remove_client(conn)

    def _remove_client(self, conn: socket.socket) -> None:
        with self._lock:
            self._clients.discard(conn)
        try:
            conn.close()
        except OSError:
            pass

    def _send_to_client(self, conn: socket.socket, event: dict[str, Any]) -> bool:
        payload = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            conn.sendall(payload)
            return True
        except OSError:
            self._remove_client(conn)
            return False

    def broadcast(self, event: dict[str, Any]) -> None:
        with self._lock:
            if event.get("type") == "status":
                self._last_status_event = dict(event)
            clients = list(self._clients)
        for conn in clients:
            self._send_to_client(conn, event)

    def request_approval(self, decision: RouteDecision, timeout: float = 30.0) -> str:
        if not self.has_clients:
            return default_approval_gate(decision)

        req_id = uuid.uuid4().hex[:12]
        ev = threading.Event()
        slot = ["cancel"]
        with self._lock:
            self._pending_approvals[req_id] = (ev, slot)

        title, subtitle, primary_label, secondary_label = _approval_labels(decision)
        self.broadcast(
            {
                "type": "approval_request",
                "request_id": req_id,
                "intent": decision.intent.value,
                "title": title,
                "subtitle": subtitle,
                "primary_label": primary_label,
                "secondary_label": secondary_label,
            }
        )
        try:
            answered = ev.wait(timeout=timeout)
            if not answered:
                self.broadcast({"type": "idle"})
                return "cancel"
            return slot[0]
        finally:
            with self._lock:
                self._pending_approvals.pop(req_id, None)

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
            pending = list(self._pending_approvals.values())
            self._pending_approvals.clear()
        for ev, slot in pending:
            slot[0] = "cancel"
            ev.set()
        for conn in clients:
            try:
                conn.close()
            except OSError:
                pass
        self._sock_path.unlink(missing_ok=True)


def run_inline_prompt(
    instruction: str,
    *,
    probe: Any,
    gatekeeper: Gatekeeper,
    stitcher: ScreenpipeContextStitcher,
    router: IntentRouter,
    executor: ActionExecutor,
    on_thinking: Callable[[str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
) -> dict[str, Any]:
    """Route an explicit user instruction typed into the floating glass capsule."""
    clean_instruction = instruction.strip()
    if not clean_instruction:
        return {
            "source_app": "ClipAgent",
            "gate": {"allowed": False, "reason": "empty_instruction"},
            "backend": router.backend_name,
            "decision": None,
            "action": None,
        }

    raw_snap = probe.read()
    verdict = gatekeeper.evaluate(raw_snap, allow_duplicate=True)
    is_sensitive = verdict.reason in {"concealed_type", "blocked_app", "secret_detected", "otp_code"}

    # Attach clipboard content as context whenever it isn't sensitive (even if short or bare URL!).
    safe_clip_text = raw_snap.text.strip() if not is_sensitive else ""
    safe_image_path = raw_snap.image_path if not is_sensitive else None

    if safe_clip_text and safe_clip_text != clean_instruction:
        merged_text = f"User instruction: {clean_instruction}\n\nClipboard content:\n{safe_clip_text}"
    else:
        merged_text = clean_instruction

    if on_thinking is not None:
        on_thinking("Reading screenshot…" if safe_image_path else "Thinking…")

    synthetic = ClipboardSnapshot(
        change_count=raw_snap.change_count,
        text=merged_text,
        types=raw_snap.types or ("public.utf8-plain-text",),
        frontmost_app=raw_snap.frontmost_app or "ClipAgent",
        timestamp=time.time(),
        image_path=safe_image_path,
        image_mime_type=raw_snap.image_mime_type if safe_image_path else None,
    )
    enriched = stitcher.enrich(synthetic, trigger_mode="inline_prompt")
    decision = router.route(enriched)
    if decision.intent == IntentType.IGNORE:
        decision = replace(
            decision,
            intent=IntentType.CHAT_REPLY if (decision.body or decision.summary) else IntentType.TODO_TASK,
            title=decision.title or clean_instruction[:60],
            summary=decision.summary or clean_instruction,
            body=decision.body or decision.summary or clean_instruction,
        )
    action = executor.execute(decision, source_app=synthetic.frontmost_app)
    if on_result is not None:
        on_result(decision, action)
    return {
        "source_app": synthetic.frontmost_app,
        "screen_context_attached": bool(enriched.screen_context),
        "gate": {"allowed": True, "reason": "inline_prompt"},
        "backend": router.backend_name,
        "decision": decision.to_dict(),
        "action": {
            "executed": action.executed,
            "status": action.status,
            "requires_approval": action.requires_approval,
            "detail": action.detail,
        },
    }


def run_clipboard_now(
    *,
    probe: Any,
    gatekeeper: Gatekeeper,
    stitcher: ScreenpipeContextStitcher,
    router: IntentRouter,
    executor: ActionExecutor,
    on_thinking: Callable[[str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
) -> dict[str, Any]:
    """Act immediately on whatever is currently in the clipboard when the user clicks the capsule button."""
    raw_snap = probe.read()
    text = raw_snap.text.strip()
    if not text and not raw_snap.image_path:
        empty_act = ActionResult(
            executed=False,
            status="ignored",
            intent=IntentType.IGNORE,
            detail="Clipboard is empty — copy text or a screenshot first",
        )
        if on_result is not None:
            on_result(
                RouteDecision(
                    intent=IntentType.IGNORE,
                    confidence=1.0,
                    reasoning="Copy text or a screenshot first",
                ),
                empty_act,
            )
        return {
            "source_app": raw_snap.frontmost_app,
            "gate": {"allowed": False, "reason": "empty"},
            "backend": router.backend_name,
            "decision": None,
            "action": None,
        }

    verdict = gatekeeper.evaluate(raw_snap, allow_duplicate=True)
    if verdict.reason in {"concealed_type", "blocked_app", "secret_detected", "otp_code"}:
        sec_dec = RouteDecision(
            intent=IntentType.IGNORE,
            confidence=1.0,
            reasoning="Protected password/secret skipped",
        )
        sec_act = ActionResult(
            executed=False,
            status="ignored",
            intent=IntentType.IGNORE,
            detail="Protected password/secret skipped",
        )
        if on_result is not None:
            on_result(sec_dec, sec_act)
        return {
            "source_app": raw_snap.frontmost_app,
            "gate": {"allowed": False, "reason": verdict.reason},
            "backend": router.backend_name,
            "decision": None,
            "action": None,
        }

    if on_thinking is not None:
        on_thinking("Reading screenshot…" if raw_snap.has_image else "Thinking…")

    enriched = stitcher.enrich(raw_snap, trigger_mode="manual_click")
    decision = router.route(enriched)
    if decision.intent == IntentType.IGNORE and text:
        # User explicitly clicked "Act on Clipboard" -> save as clean note or copy summary
        decision = replace(
            decision,
            intent=IntentType.NOTE,
            title=decision.title or text.splitlines()[0][:52],
            summary=decision.summary or text[:180],
            body=decision.body or decision.summary or text,
        )
    action = executor.execute(decision, source_app=raw_snap.frontmost_app or "ClipAgent")
    if on_result is not None:
        on_result(decision, action)
    return {
        "source_app": raw_snap.frontmost_app,
        "screen_context_attached": bool(enriched.screen_context),
        "gate": {"allowed": True, "reason": "manual_click"},
        "backend": router.backend_name,
        "decision": decision.to_dict(),
        "action": {
            "executed": action.executed,
            "status": action.status,
            "requires_approval": action.requires_approval,
            "detail": action.detail,
        },
    }
