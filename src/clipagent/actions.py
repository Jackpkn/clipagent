from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from typing import Callable

from clipagent.models import ActionResult, IntentType, RouteDecision

CommandRunner = Callable[[list[str]], tuple[int, str]]
ApprovalPrompt = Callable[[RouteDecision], str]


def escape_applescript_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def default_command_runner(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=35.0,
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    return (proc.returncode, output.strip())


def default_macos_hud_approval(
    decision: RouteDecision,
    *,
    runner: CommandRunner = default_command_runner,
) -> str:
    """Shows a native macOS approval HUD card for high-blast-radius actions."""
    if decision.intent == IntentType.EMAIL_SEND:
        preview = (
            f"To: {decision.recipient or '(unspecified)'}\n"
            f"Subject: {decision.subject}\n\n"
            f"{decision.body[:280]}"
        )
        escaped = escape_applescript_string(preview)
        script = (
            f'display dialog "{escaped}" '
            'with title "ClipAgent — Approve Sending Email?" '
            'buttons {"Cancel", "Save Draft Only", "Approve & Send"} '
            'default button "Save Draft Only" giving up after 30'
        )
    else:
        preview = f"Event: {decision.title or decision.summary}\nWhen: {decision.due_date or 'TBD'}"
        escaped = escape_applescript_string(preview)
        script = (
            f'display dialog "{escaped}" '
            'with title "ClipAgent — Confirm Calendar Action" '
            'buttons {"Cancel", "Approve"} '
            'default button "Approve" giving up after 30'
        )

    code, out = runner(["/usr/bin/osascript", "-e", script])
    if code != 0 or "gave up:true" in out:
        return "cancel"
    if "Approve" in out:
        return "approve"
    if "Save Draft Only" in out:
        return "draft"
    return "cancel"


class ActionExecutor:
    """Tiered autonomy action dispatcher with local inbox persistence and macOS HUD gates."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        command_runner: CommandRunner = default_command_runner,
        approval_prompt: ApprovalPrompt | None = None,
        macos_integrations: bool = True,
        dry_run: bool = False,
    ) -> None:
        self._state_dir = state_dir or (Path.home() / ".clipagent")
        self._runner = command_runner
        self._approval_prompt = approval_prompt or (
            lambda dec: default_macos_hud_approval(dec, runner=self._runner)
        )
        self._macos_integrations = macos_integrations
        self._dry_run = dry_run

    def _append_jsonl(self, filename: str, record: dict) -> Path:
        self._state_dir.mkdir(parents=True, exist_ok=True)
        target = self._state_dir / filename
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return target

    def _notify(self, title: str, subtitle: str) -> None:
        if not self._macos_integrations or self._dry_run:
            return
        t = escape_applescript_string(title[:80])
        s = escape_applescript_string(subtitle[:140])
        self._runner(
            [
                "/usr/bin/osascript",
                "-e",
                f'display notification "{s}" with title "{t}"',
            ]
        )

    def _stage_email_draft(self, decision: RouteDecision, *, send_immediately: bool = False) -> ActionResult:
        now = datetime.now(timezone.utc).isoformat()
        draft_record = {
            "created_at": now,
            "recipient": decision.recipient,
            "subject": decision.subject,
            "body": decision.body,
            "sent": send_immediately,
        }
        drafts_path = self._append_jsonl("drafts.jsonl", draft_record)

        if self._macos_integrations:
            subj = escape_applescript_string(decision.subject or "Follow-up")
            body = escape_applescript_string(decision.body or "")
            recip = escape_applescript_string(decision.recipient or "")
            recipient_clause = (
                f'make new to recipient at end of to recipients with properties {{address:"{recip}"}}'
                if recip and "@" in recip
                else ""
            )
            send_clause = "send msg" if send_immediately else ""
            visible = "false" if send_immediately else "true"
            script = (
                'tell application "Mail"\n'
                f'  set msg to make new outgoing message with properties {{subject:"{subj}", content:"{body}", visible:{visible}}}\n'
                "  tell msg\n"
                f"    {recipient_clause}\n"
                "  end tell\n"
                f"  {send_clause}\n"
                "end tell"
            )
            self._runner(["/usr/bin/osascript", "-e", script])

        status = "sent_email" if send_immediately else "staged_email_draft"
        label = "Email sent" if send_immediately else "Email draft staged"
        self._notify(f"ClipAgent: {label}", f"{decision.recipient or 'Draft'} — {decision.subject}")
        return ActionResult(
            executed=True,
            status=status,
            intent=decision.intent,
            detail=f"{label}: {decision.subject} ({drafts_path})",
            requires_approval=send_immediately,
            metadata={"drafts_file": str(drafts_path)},
        )

    def execute(self, decision: RouteDecision, *, source_app: str = "Unknown") -> ActionResult:
        now = datetime.now(timezone.utc).isoformat()

        if decision.intent == IntentType.IGNORE:
            return ActionResult(
                executed=False,
                status="ignored",
                intent=IntentType.IGNORE,
                detail=decision.reasoning or "Non-actionable clipboard snippet",
            )

        requires_gate = decision.intent in {IntentType.EMAIL_SEND, IntentType.CALENDAR_EVENT}

        if self._dry_run:
            return ActionResult(
                executed=False,
                status="dry_run",
                intent=decision.intent,
                detail=(
                    f"[DRY RUN] Would handle {decision.intent.value}: "
                    f"{decision.title or decision.subject or decision.summary}"
                ),
                requires_approval=requires_gate,
            )

        # Tier 2: High-blast-radius actions require explicit human confirmation via HUD
        if decision.intent == IntentType.EMAIL_SEND:
            choice = self._approval_prompt(decision)
            if choice == "approve":
                result = self._stage_email_draft(decision, send_immediately=True)
            elif choice == "draft":
                downgraded = self._stage_email_draft(decision, send_immediately=False)
                result = ActionResult(
                    executed=True,
                    status=downgraded.status,
                    intent=decision.intent,
                    detail=downgraded.detail,
                    requires_approval=True,
                    metadata=downgraded.metadata,
                )
            else:
                result = ActionResult(
                    executed=False,
                    status="cancelled_by_user",
                    intent=decision.intent,
                    detail="User cancelled email send in approval HUD",
                    requires_approval=True,
                )
            self._append_jsonl(
                "audit.jsonl",
                {"timestamp": now, "source_app": source_app, "intent": decision.intent.value, "status": result.status},
            )
            return result

        if decision.intent == IntentType.CALENDAR_EVENT:
            choice = self._approval_prompt(decision)
            if choice != "approve":
                result = ActionResult(
                    executed=False,
                    status="cancelled_by_user",
                    intent=decision.intent,
                    detail="User cancelled calendar event in approval HUD",
                    requires_approval=True,
                )
            else:
                path = self._append_jsonl(
                    "calendar_inbox.jsonl",
                    {"created_at": now, "title": decision.title, "due_date": decision.due_date, "summary": decision.summary},
                )
                self._notify("ClipAgent: Event Queued", decision.title or decision.summary)
                result = ActionResult(
                    executed=True,
                    status="scheduled_calendar_item",
                    intent=decision.intent,
                    detail=f"Saved approved event '{decision.title}' ({path})",
                    requires_approval=True,
                )
            self._append_jsonl(
                "audit.jsonl",
                {"timestamp": now, "source_app": source_app, "intent": decision.intent.value, "status": result.status},
            )
            return result

        # Tier 1: Low-blast-radius actions auto-stage silently + toast
        if decision.intent == IntentType.EMAIL_DRAFT:
            result = self._stage_email_draft(decision, send_immediately=False)
        elif decision.intent == IntentType.TODO_TASK:
            title = decision.title or decision.summary or "Clipboard Task"
            todos_path = self._append_jsonl(
                "todos.jsonl",
                {
                    "created_at": now,
                    "title": title,
                    "summary": decision.summary,
                    "due_date": decision.due_date,
                    "source_app": source_app,
                },
            )
            if self._macos_integrations:
                esc_title = escape_applescript_string(title)
                esc_body = escape_applescript_string(decision.summary or "")
                script = (
                    'tell application "Reminders"\n'
                    "  tell default list\n"
                    f'    make new reminder with properties {{name:"{esc_title}", body:"{esc_body}"}}\n'
                    "  end tell\n"
                    "end tell"
                )
                self._runner(["/usr/bin/osascript", "-e", script])
            self._notify("ClipAgent: Added To-Do", title)
            result = ActionResult(
                executed=True,
                status="created_todo",
                intent=decision.intent,
                detail=f"Added To-Do '{title}' ({todos_path})",
                metadata={"todos_file": str(todos_path)},
            )
        else:
            # NOTE intent
            self._state_dir.mkdir(parents=True, exist_ok=True)
            notes_path = self._state_dir / "notes.md"
            with notes_path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n## {now} ({source_app})\n{decision.body or decision.summary}\n")
            self._notify("ClipAgent: Saved Note", decision.title or "Clipped note saved")
            result = ActionResult(
                executed=True,
                status="saved_note",
                intent=decision.intent,
                detail=f"Saved note to {notes_path}",
            )

        self._append_jsonl(
            "audit.jsonl",
            {"timestamp": now, "source_app": source_app, "intent": decision.intent.value, "status": result.status},
        )
        return result

