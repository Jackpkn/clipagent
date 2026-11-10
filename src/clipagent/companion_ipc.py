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
from clipagent.context import (
    ScreenpipeContextStitcher,
    capture_active_screen_image,
    should_auto_capture_screen,
)
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ActionResult, ClipboardSnapshot, IntentType, RouteDecision
from clipagent.router import IntentRouter, _CODE_SIGNAL_RE, _STACK_TRACE_RE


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
            "body": "",
            "can_undo": False,
        }

    dec_title = (decision.title if decision else "") or ""
    dec_subj = (decision.subject if decision else "") or ""
    dec_recip = (decision.recipient if decision else "") or ""
    dec_sum = (decision.summary if decision else "") or ""
    dec_body = (decision.body if decision else "") or ""
    dec_due = (decision.due_date if decision else "") or ""
    card_body = ""

    if status == "staged_email_draft":
        is_gmail = "Gmail" in action.detail or action.metadata.get("target") == "gmail"
        title = "Gmail opened" if is_gmail else "Draft ready"
        subtitle = dec_subj or dec_recip or dec_sum
        card_body = dec_body.strip()
        can_undo = True
    elif status == "sent_email":
        title = "Email sent"
        subtitle = dec_recip or dec_subj
        card_body = dec_body.strip()
        can_undo = False
    elif status == "scheduled_calendar_item":
        title = "Event scheduled"
        subtitle = dec_title or dec_due or dec_sum
        card_body = dec_body.strip() or dec_sum.strip()
        can_undo = True
    elif status == "created_issue_ticket":
        title = "Issue opened"
        subtitle = dec_title or dec_sum
        card_body = dec_body.strip()
        can_undo = True
    elif status == "executed_command":
        title = dec_title or "Command executed"
        subtitle = (decision.command if decision else "") or dec_sum
        card_body = str(action.metadata.get("output") or dec_body or dec_sum).strip()
        can_undo = False
    elif status == "copied_chat_reply":
        title = "Copied — press ⌘V"
        subtitle = (dec_body or dec_sum).replace("\n", " ")[:64]
        card_body = (dec_body or dec_sum).strip()
        can_undo = True
    elif status == "created_todo":
        title = "Added Reminder"
        subtitle = dec_title or dec_sum
        card_body = dec_body.strip()
        can_undo = True
    elif status == "saved_note":
        title = "Saved Note"
        subtitle = dec_title or dec_sum[:60]
        card_body = (dec_body or dec_sum).strip()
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
        card_body = dec_body.strip()
        can_undo = False

    return {
        "type": "done",
        "status": status,
        "title": title[:48],
        "subtitle": subtitle.strip()[:72],
        "body": card_body[:2400],
        "can_undo": can_undo,
    }


def _pins_file_path(state_dir: Path | None = None) -> Path:
    root = (state_dir or (Path.home() / ".clipagent")).expanduser()
    return root / "pins.json"


def list_pinned_items(state_dir: Path | None = None) -> list[dict[str, Any]]:
    path = _pins_file_path(state_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            out: list[dict[str, Any]] = []
            for entry in raw:
                if isinstance(entry, dict) and (entry.get("title") or entry.get("body")):
                    copied = dict(entry)
                    copied["pinned"] = True
                    out.append(copied)
            return out
    except Exception:
        pass
    return []


def pin_history_item(state_dir: Path | None = None, item: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if not item or not isinstance(item, dict):
        return list_pinned_items(state_dir)
    path = _pins_file_path(state_dir)
    current = list_pinned_items(state_dir)
    item_id = str(item.get("id") or f"pin-{uuid.uuid4().hex[:8]}")
    item_body = str(item.get("body") or "").strip()
    filtered = [
        p
        for p in current
        if str(p.get("id") or "") != item_id and (not item_body or str(p.get("body") or "").strip() != item_body)
    ]
    pinned_entry = {
        "id": item_id,
        "title": str(item.get("title") or "Pinned Snippet")[:60],
        "subtitle": str(item.get("subtitle") or "Pinned"),
        "body": item_body[:1600],
        "intent": str(item.get("intent") or "note"),
        "status": str(item.get("status") or "pinned"),
        "source_app": str(item.get("source_app") or "ClipAgent"),
        "timestamp": str(item.get("timestamp") or ""),
        "pinned": True,
    }
    updated = [pinned_entry, *filtered][:25]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return updated


def unpin_history_item(state_dir: Path | None = None, item_id: str = "") -> list[dict[str, Any]]:
    clean_id = (item_id or "").strip()
    path = _pins_file_path(state_dir)
    current = list_pinned_items(state_dir)
    updated = [p for p in current if str(p.get("id") or "") != clean_id]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return updated


def suggest_quick_actions(
    text: str = "",
    *,
    has_image: bool = False,
    has_selection: bool = False,
    source_app: str = "",
) -> list[dict[str, str]]:
    """Return 3-4 contextual one-click quick action chips based on clipboard/selection/image."""
    cleaned = (text or "").strip()
    if has_image and not cleaned:
        return [
            {"label": "Extract Text", "instruction": "Extract all text and key details from this image"},
            {"label": "Summarize", "instruction": "Summarize the key points in this screenshot"},
            {"label": "Create Task", "instruction": "Create a reminder task from this screenshot"},
            {"label": "Schedule Event", "instruction": "Schedule a calendar event from this screenshot"},
        ]

    if cleaned and _STACK_TRACE_RE.search(cleaned):
        return [
            {"label": "Explain Error", "instruction": "Explain the root cause of this error and how to fix it"},
            {"label": "Open Issue", "instruction": "Create a bug report issue ticket for this crash"},
            {"label": "Suggest Fix", "instruction": "Write the code fix for this stack trace"},
        ]

    if cleaned and _CODE_SIGNAL_RE.search(cleaned):
        return [
            {"label": "Explain Code", "instruction": "Explain what this code does concisely"},
            {"label": "Refactor", "instruction": "Refactor and clean up this code"},
            {"label": "Find Bugs", "instruction": "Check this code for edge cases or bugs"},
        ]

    return [
        {"label": "Draft Reply", "instruction": "Write a concise, natural reply to this message"},
        {"label": "Summarize", "instruction": "Summarize this into key bullet points"},
        {"label": "Fix Grammar", "instruction": "Polish and fix grammar while keeping the tone natural"},
        {"label": "Make Shorter", "instruction": "Rewrite this to be much shorter and more direct"},
    ]


def load_recent_history(
    state_dir: Path | None = None,
    *,
    limit: int = 10,
    query: str = "",
) -> list[dict[str, Any]]:
    """Return recent ClipAgent actions and generated snippets (with pins first and optional search filter)."""
    root = (state_dir or (Path.home() / ".clipagent")).expanduser()
    pinned_items = list_pinned_items(root)
    pinned_ids = {str(p.get("id") or "") for p in pinned_items}
    pinned_bodies = {str(p.get("body") or "").strip() for p in pinned_items if str(p.get("body") or "").strip()}
    recent_items: list[dict[str, Any]] = []

    def _read_jsonl(fname: str) -> list[dict[str, Any]]:
        fpath = root / fname
        if not fpath.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for raw_line in fpath.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
            except json.JSONDecodeError:
                continue
        return rows

    replies_by_ts = {str(r.get("created_at") or ""): str(r.get("reply") or "") for r in _read_jsonl("replies.jsonl")}
    drafts_by_ts = {str(d.get("created_at") or ""): str(d.get("body") or "") for d in _read_jsonl("drafts.jsonl")}
    todos_by_ts = {
        str(t.get("created_at") or ""): str(t.get("summary") or t.get("title") or "")
        for t in _read_jsonl("todos.jsonl")
    }
    issues_by_ts = {str(i.get("created_at") or ""): str(i.get("body") or "") for i in _read_jsonl("issues.jsonl")}
    cmds_by_ts = {
        str(c.get("created_at") or ""): str(c.get("output") or c.get("command") or "")
        for c in _read_jsonl("commands.jsonl")
    }

    audit_rows = _read_jsonl("audit.jsonl")
    for idx, rec in enumerate(reversed(audit_rows)):
        ts = str(rec.get("timestamp") or "")
        intent = str(rec.get("intent") or "note")
        status = str(rec.get("status") or "done")
        label = str(rec.get("label") or "").strip()
        app = str(rec.get("source_app") or "ClipAgent")
        body = (
            cmds_by_ts.get(ts)
            or replies_by_ts.get(ts)
            or drafts_by_ts.get(ts)
            or issues_by_ts.get(ts)
            or todos_by_ts.get(ts)
            or label
        ).strip()
        if not label and not body:
            continue
        item_id = f"hist-{idx}-{ts[-12:]}"
        if item_id in pinned_ids or (body and body in pinned_bodies):
            continue
        recent_items.append(
            {
                "id": item_id,
                "title": (label or intent.replace("_", " ").title())[:60],
                "subtitle": f"{app} · {intent.replace('_', ' ')}",
                "body": body[:1600],
                "intent": intent,
                "status": status,
                "source_app": app,
                "timestamp": ts,
                "pinned": False,
            }
        )

    combined = [*pinned_items, *recent_items]
    clean_q = (query or "").strip().lower()
    if clean_q:
        combined = [
            it
            for it in combined
            if clean_q in str(it.get("title") or "").lower()
            or clean_q in str(it.get("subtitle") or "").lower()
            or clean_q in str(it.get("body") or "").lower()
            or clean_q in str(it.get("intent") or "").lower()
        ]
    return combined[:limit]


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
        self._last_history_event: dict[str, Any] | None = None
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
            cached_history = self._last_history_event
        if cached_status is not None:
            self._send_to_client(conn, cached_status)
        if cached_history is not None:
            self._send_to_client(conn, cached_history)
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
            ev_type = event.get("type")
            if ev_type == "status":
                self._last_status_event = dict(event)
            elif ev_type == "history_list":
                self._last_history_event = dict(event)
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


def _is_sensitive_text(gatekeeper: Gatekeeper, text: str, app: str = "ClipAgent") -> bool:
    if not text.strip():
        return False
    snap = ClipboardSnapshot(
        change_count=0,
        text=text,
        types=("public.utf8-plain-text",),
        frontmost_app=app,
    )
    verdict = gatekeeper.evaluate(snap, allow_duplicate=True)
    return verdict.reason in {"concealed_type", "blocked_app", "secret_detected", "otp_code"}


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
    selected_text: str = "",
    dropped_text: str = "",
    dropped_image_path: str = "",
    dropped_label: str = "",
    include_screen: bool = False,
    source_app_override: str = "",
    previous_output: str = "",
    is_voice: bool = False,
    state_dir: Path | None = None,
    screen_capturer: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Route an explicit user instruction (with optional selection, drag-and-drop, screen look, refinement, or voice)."""
    clean_instruction = instruction.strip()
    clean_prev = previous_output.strip()
    has_extra_input = bool(
        selected_text.strip()
        or dropped_text.strip()
        or dropped_image_path.strip()
        or include_screen
        or clean_prev
    )
    if not clean_instruction and has_extra_input:
        clean_instruction = "Analyze and act on this content"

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

    eff_app = source_app_override.strip() or raw_snap.frontmost_app or "ClipAgent"
    safe_clip_text = raw_snap.text.strip() if not is_sensitive else ""
    safe_image_path = raw_snap.image_path if not is_sensitive else ""
    safe_ocr_text = raw_snap.ocr_text.strip() if not is_sensitive else ""

    safe_selected_text = (
        selected_text.strip()
        if selected_text.strip() and not _is_sensitive_text(gatekeeper, selected_text, eff_app)
        else ""
    )
    safe_dropped_text = (
        dropped_text.strip()
        if dropped_text.strip() and not _is_sensitive_text(gatekeeper, dropped_text, eff_app)
        else ""
    )
    safe_previous_output = (
        clean_prev
        if clean_prev and not _is_sensitive_text(gatekeeper, clean_prev, eff_app)
        else ""
    )
    valid_dropped_img = (
        dropped_image_path.strip()
        if dropped_image_path.strip() and Path(dropped_image_path.strip()).is_file()
        else ""
    )

    context_blocks: list[str] = [f"User instruction: {clean_instruction}"]
    if safe_previous_output:
        context_blocks.append(f"Previous ClipAgent output to refine:\n{safe_previous_output}")
    if safe_dropped_text:
        lbl = dropped_label.strip() or "Dropped Item"
        context_blocks.append(f"Dropped content ({lbl}):\n{safe_dropped_text}")
    if safe_selected_text and safe_selected_text != clean_instruction:
        context_blocks.append(f"Highlighted selection in {eff_app}:\n{safe_selected_text}")
    if (
        safe_clip_text
        and not safe_previous_output
        and safe_clip_text != clean_instruction
        and safe_clip_text != safe_selected_text
        and safe_clip_text != safe_dropped_text
    ):
        context_blocks.append(f"Clipboard content:\n{safe_clip_text}")

    merged_text = "\n\n".join(context_blocks) if len(context_blocks) > 1 else clean_instruction

    has_explicit_ctx = bool(
        safe_previous_output
        or safe_dropped_text
        or safe_selected_text
        or safe_clip_text
        or valid_dropped_img
        or safe_image_path
    )
    wants_screen = include_screen or should_auto_capture_screen(
        clean_instruction,
        has_explicit_context=has_explicit_ctx,
    )
    captured_screen_path = ""
    if wants_screen and not valid_dropped_img:
        if screen_capturer is not None:
            captured_screen_path = screen_capturer() or ""
        else:
            captured_screen_path = capture_active_screen_image(state_dir)

    final_image_path = valid_dropped_img or captured_screen_path or safe_image_path
    final_mime = ""
    if final_image_path:
        suffix = Path(final_image_path).suffix.lower()
        final_mime = "image/jpeg" if suffix in {".jpg", ".jpeg"} else (raw_snap.image_mime_type or "image/png")

    if on_thinking is not None:
        if safe_previous_output:
            on_thinking("Refining response…")
        elif is_voice:
            on_thinking("Processing voice command…")
        elif valid_dropped_img:
            on_thinking(f"Inspecting {dropped_label or 'dropped image'}…")
        elif captured_screen_path or wants_screen:
            on_thinking("Looking at your screen…")
        elif safe_image_path:
            on_thinking("Reading screenshot…")
        elif safe_dropped_text:
            on_thinking(f"Reading {dropped_label or 'dropped file'}…")
        elif safe_selected_text:
            on_thinking(f"Reading selection in {eff_app}…")
        else:
            on_thinking("Thinking…")

    final_ocr_text = (
        safe_ocr_text
        if final_image_path and final_image_path == safe_image_path and not valid_dropped_img and not captured_screen_path
        else ""
    )
    synthetic = ClipboardSnapshot(
        change_count=raw_snap.change_count,
        text=merged_text,
        types=raw_snap.types or ("public.utf8-plain-text",),
        frontmost_app=eff_app,
        timestamp=time.time(),
        image_path=final_image_path,
        image_mime_type=final_mime,
        ocr_text=final_ocr_text,
    )
    trig_mode = "voice_prompt" if is_voice else ("refine_prompt" if safe_previous_output else "inline_prompt")
    enriched = stitcher.enrich(synthetic, trigger_mode=trig_mode)
    decision = router.route(enriched)
    if decision.intent == IntentType.IGNORE:
        prefer_reply = bool(
            decision.body
            or decision.summary
            or safe_previous_output
            or safe_selected_text
            or safe_dropped_text
            or final_image_path
            or wants_screen
        )
        fallback_body = (
            decision.body
            or decision.summary
            or safe_previous_output
            or safe_selected_text
            or safe_dropped_text
            or clean_instruction
        )
        decision = replace(
            decision,
            intent=IntentType.CHAT_REPLY if prefer_reply else IntentType.TODO_TASK,
            title=decision.title or clean_instruction[:60],
            summary=decision.summary or clean_instruction,
            body=fallback_body,
        )
    action = executor.execute(decision, source_app=synthetic.frontmost_app)
    if on_result is not None:
        on_result(decision, action)
    return {
        "source_app": synthetic.frontmost_app,
        "screen_context_attached": bool(enriched.screen_context or captured_screen_path),
        "screen_image_captured": bool(captured_screen_path),
        "selected_text_attached": bool(safe_selected_text),
        "dropped_attached": bool(safe_dropped_text or valid_dropped_img),
        "refined_from_previous": bool(safe_previous_output),
        "voice_command": bool(is_voice),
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
