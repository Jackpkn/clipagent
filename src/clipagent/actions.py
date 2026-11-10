from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable

from clipagent.contacts import ContactResolver, extract_recipient_hint
from clipagent.integrations import (
    build_apple_calendar_script,
    build_github_issue_url,
    build_gmail_compose_url,
    build_google_calendar_url,
    build_linear_issue_url,
    parse_event_window,
)
from clipagent.models import ActionResult, IntentType, RouteDecision

CommandRunner = Callable[[list[str]], tuple[int, str]]
ApprovalPrompt = Callable[[RouteDecision], str]
ClipboardWriter = Callable[[str], None]
SelfWriteHook = Callable[[str], None]

VALID_EMAIL_TARGETS = frozenset({"apple-mail", "gmail", "both"})
VALID_CALENDAR_TARGETS = frozenset({"apple-calendar", "gcal", "both"})
VALID_ISSUE_TARGETS = frozenset({"github", "linear", "local"})
VALID_NOTE_TARGETS = frozenset({"markdown", "apple-notes", "obsidian", "both"})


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


def default_clipboard_writer(text: str) -> None:
    subprocess.run(
        ["/usr/bin/pbcopy"],
        input=text,
        text=True,
        timeout=3.0,
        check=False,
    )


def default_approval_gate(decision: RouteDecision) -> str:
    """Safe headless default gate when no UI approval surface is attached."""
    if decision.intent == IntentType.EMAIL_SEND:
        return "draft"
    return "approve"


class ActionExecutor:
    """Tiered autonomy dispatcher with Contacts, Gmail/GCal, Chat Reply, Issue Tickets, and Undo."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        command_runner: CommandRunner = default_command_runner,
        approval_prompt: ApprovalPrompt | None = None,
        notification_hook: Callable[[str, str], None] | None = None,
        clipboard_writer: ClipboardWriter | None = None,
        on_self_write: SelfWriteHook | None = None,
        contact_resolver: ContactResolver | None = None,
        email_target: str | None = None,
        calendar_target: str | None = None,
        issue_target: str | None = None,
        note_target: str | None = None,
        github_repo: str | None = None,
        linear_team: str | None = None,
        obsidian_vault: str | None = None,
        macos_integrations: bool = True,
        dry_run: bool = False,
    ) -> None:
        self._state_dir = state_dir or (Path.home() / ".clipagent")
        self._runner = command_runner
        self._approval_prompt = approval_prompt or default_approval_gate
        self._notification_hook = notification_hook
        self._clipboard_writer = clipboard_writer or default_clipboard_writer
        self._on_self_write = on_self_write
        self._macos_integrations = macos_integrations
        self._dry_run = dry_run
        self._contacts = contact_resolver or ContactResolver(
            state_dir=self._state_dir,
            command_runner=self._runner,
            macos_contacts=macos_integrations,
        )
        raw_email = (email_target or os.environ.get("CLIPAGENT_EMAIL_TARGET") or "apple-mail").lower()
        self._email_target = raw_email if raw_email in VALID_EMAIL_TARGETS else "apple-mail"

        raw_cal = (calendar_target or os.environ.get("CLIPAGENT_CALENDAR_TARGET") or "apple-calendar").lower()
        self._calendar_target = raw_cal if raw_cal in VALID_CALENDAR_TARGETS else "apple-calendar"

        raw_issue = (issue_target or os.environ.get("CLIPAGENT_ISSUE_TARGET") or "github").lower()
        self._issue_target = raw_issue if raw_issue in VALID_ISSUE_TARGETS else "github"

        raw_note = (note_target or os.environ.get("CLIPAGENT_NOTE_TARGET") or "markdown").lower()
        self._note_target = raw_note if raw_note in VALID_NOTE_TARGETS else "markdown"

        self._github_repo = github_repo if github_repo is not None else os.environ.get("CLIPAGENT_GITHUB_REPO", "")
        self._linear_team = linear_team if linear_team is not None else os.environ.get("CLIPAGENT_LINEAR_TEAM", "")
        self._obsidian_vault = (
            obsidian_vault if obsidian_vault is not None else os.environ.get("CLIPAGENT_OBSIDIAN_VAULT", "")
        )

    def set_targets(
        self,
        *,
        email_target: str | None = None,
        calendar_target: str | None = None,
        issue_target: str | None = None,
        note_target: str | None = None,
        github_repo: str | None = None,
        linear_team: str | None = None,
        obsidian_vault: str | None = None,
    ) -> None:
        if email_target and email_target in VALID_EMAIL_TARGETS:
            self._email_target = email_target
        if calendar_target and calendar_target in VALID_CALENDAR_TARGETS:
            self._calendar_target = calendar_target
        if issue_target and issue_target in VALID_ISSUE_TARGETS:
            self._issue_target = issue_target
        if note_target and note_target in VALID_NOTE_TARGETS:
            self._note_target = note_target
        if github_repo is not None:
            self._github_repo = github_repo
        if linear_team is not None:
            self._linear_team = linear_team
        if obsidian_vault is not None:
            self._obsidian_vault = obsidian_vault

    def _append_jsonl(self, filename: str, record: dict[str, Any]) -> Path:
        self._state_dir.mkdir(parents=True, exist_ok=True)
        target = self._state_dir / filename
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return target

    def _pop_last_jsonl(self, filename: str) -> dict[str, Any] | None:
        target = self._state_dir / filename
        if not target.is_file():
            return None
        lines = [ln for ln in target.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            return None
        last = json.loads(lines[-1])
        remaining = "\n".join(lines[:-1]) + ("\n" if len(lines) > 1 else "")
        target.write_text(remaining, encoding="utf-8")
        return last

    def _notify(self, title: str, subtitle: str) -> None:
        if self._dry_run or self._notification_hook is None:
            return
        self._notification_hook(title[:80], subtitle[:140])

    def _resolve_email_decision(self, decision: RouteDecision) -> RouteDecision:
        candidate = decision.recipient.strip()
        if not candidate:
            candidate = extract_recipient_hint(f"{decision.summary}\n{decision.body}")
        if not candidate:
            return decision
        resolved = self._contacts.resolve(candidate)
        if resolved:
            return replace(decision, recipient=resolved)
        return decision

    def _stage_email_draft(self, decision: RouteDecision, *, send_immediately: bool = False) -> ActionResult:
        now = datetime.now(timezone.utc).isoformat()
        use_apple_mail = self._email_target in {"apple-mail", "both"}
        use_gmail = self._email_target in {"gmail", "both"}

        draft_record = {
            "created_at": now,
            "recipient": decision.recipient,
            "subject": decision.subject,
            "body": decision.body,
            "target": self._email_target,
            "sent": bool(send_immediately and use_apple_mail),
        }
        drafts_path = self._append_jsonl("drafts.jsonl", draft_record)

        gmail_url = ""
        if self._macos_integrations:
            if use_apple_mail:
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

            if use_gmail:
                gmail_url = build_gmail_compose_url(
                    recipient=decision.recipient,
                    subject=decision.subject or "Follow-up",
                    body=decision.body or "",
                )
                self._runner(["/usr/bin/open", gmail_url])

        actually_sent = bool(send_immediately and use_apple_mail and not use_gmail)
        status = "sent_email" if actually_sent else "staged_email_draft"
        if use_gmail and not use_apple_mail:
            label = "Gmail compose opened"
        elif actually_sent:
            label = "Email sent"
        else:
            label = "Email draft staged"

        self._notify(f"ClipAgent: {label}", f"{decision.recipient or 'Draft'} — {decision.subject}")
        return ActionResult(
            executed=True,
            status=status,
            intent=decision.intent,
            detail=f"{label}: {decision.subject} ({drafts_path})",
            requires_approval=send_immediately,
            metadata={
                "drafts_file": str(drafts_path),
                "recipient": decision.recipient,
                "target": self._email_target,
                "gmail_url": gmail_url,
            },
        )

    def execute(self, decision: RouteDecision, *, source_app: str = "Unknown") -> ActionResult:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()

        if decision.intent == IntentType.IGNORE:
            return ActionResult(
                executed=False,
                status="ignored",
                intent=IntentType.IGNORE,
                detail=decision.reasoning or "Non-actionable clipboard snippet",
            )

        if decision.intent in {IntentType.EMAIL_DRAFT, IntentType.EMAIL_SEND} and not self._dry_run:
            decision = self._resolve_email_decision(decision)

        requires_gate = decision.intent in {
            IntentType.EMAIL_SEND,
            IntentType.CALENDAR_EVENT,
            IntentType.ISSUE_TICKET,
        }

        if self._dry_run:
            return ActionResult(
                executed=False,
                status="dry_run",
                intent=decision.intent,
                detail=(
                    f"[DRY RUN] Would handle {decision.intent.value}: "
                    f"{decision.title or decision.subject or decision.summary or decision.body[:60]}"
                ),
                requires_approval=requires_gate,
            )

        # Tier 2: Human-gated actions (Email Send, Calendar Event, Issue Ticket)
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
                {
                    "timestamp": now,
                    "source_app": source_app,
                    "intent": decision.intent.value,
                    "status": result.status,
                    "label": decision.subject or decision.recipient,
                },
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
                title = decision.title or decision.summary or "Scheduled Event"
                path = self._append_jsonl(
                    "calendar_inbox.jsonl",
                    {
                        "created_at": now,
                        "title": title,
                        "due_date": decision.due_date,
                        "summary": decision.summary,
                        "target": self._calendar_target,
                    },
                )
                gcal_url = ""
                if self._macos_integrations:
                    if self._calendar_target in {"apple-calendar", "both"}:
                        start, end = parse_event_window(decision.due_date, now=now_dt)
                        cal_script = build_apple_calendar_script(
                            title=title,
                            details=decision.summary or decision.body,
                            start=start,
                            end=end,
                            now=now_dt,
                        )
                        self._runner(["/usr/bin/osascript", "-e", cal_script])
                    if self._calendar_target in {"gcal", "both"}:
                        gcal_url = build_google_calendar_url(
                            title=title,
                            details=decision.summary or decision.body,
                            due_date=decision.due_date,
                            now=now_dt,
                        )
                        self._runner(["/usr/bin/open", gcal_url])

                self._notify("ClipAgent: Event Scheduled", title)
                result = ActionResult(
                    executed=True,
                    status="scheduled_calendar_item",
                    intent=decision.intent,
                    detail=f"Scheduled event '{title}' via {self._calendar_target} ({path})",
                    requires_approval=True,
                    metadata={"calendar_file": str(path), "target": self._calendar_target, "gcal_url": gcal_url},
                )
            self._append_jsonl(
                "audit.jsonl",
                {
                    "timestamp": now,
                    "source_app": source_app,
                    "intent": decision.intent.value,
                    "status": result.status,
                    "label": decision.title or decision.summary,
                },
            )
            return result

        if decision.intent == IntentType.ISSUE_TICKET:
            choice = self._approval_prompt(decision)
            title = decision.title or decision.summary or "Bug Report"
            if choice != "approve":
                result = ActionResult(
                    executed=False,
                    status="cancelled_by_user",
                    intent=decision.intent,
                    detail="User cancelled issue creation in approval HUD",
                    requires_approval=True,
                )
            else:
                issue_url = ""
                if self._issue_target == "github":
                    issue_url = build_github_issue_url(
                        repo=self._github_repo,
                        title=title,
                        body=decision.body or decision.summary,
                    )
                elif self._issue_target == "linear":
                    issue_url = build_linear_issue_url(
                        team=self._linear_team,
                        title=title,
                        description=decision.body or decision.summary,
                    )
                issues_path = self._append_jsonl(
                    "issues.jsonl",
                    {
                        "created_at": now,
                        "title": title,
                        "body": decision.body or decision.summary,
                        "target": self._issue_target,
                        "url": issue_url,
                        "source_app": source_app,
                    },
                )
                if self._macos_integrations and issue_url:
                    self._runner(["/usr/bin/open", issue_url])
                self._notify("ClipAgent: Issue Draft Opened", title)
                result = ActionResult(
                    executed=True,
                    status="created_issue_ticket",
                    intent=decision.intent,
                    detail=f"Created {self._issue_target} issue '{title}' ({issues_path})",
                    requires_approval=True,
                    metadata={"issues_file": str(issues_path), "issue_url": issue_url},
                )
            self._append_jsonl(
                "audit.jsonl",
                {
                    "timestamp": now,
                    "source_app": source_app,
                    "intent": decision.intent.value,
                    "status": result.status,
                    "label": title,
                },
            )
            return result

        # Tier 1: Auto-executed safe actions & frontier command execution
        if decision.intent == IntentType.RUN_COMMAND:
            cmd_str = (decision.command or decision.body or "").strip()
            label = decision.title.strip() or cmd_str[:60] or "Shell Command"
            exit_code = 0
            cmd_output = ""
            if cmd_str:
                exit_code, cmd_output = self._runner(["/bin/zsh", "-lc", cmd_str])
            combined_out = (
                f"{decision.body.strip()}\n\n{cmd_output.strip()}".strip()
                if decision.body.strip() and decision.body.strip() != cmd_str and cmd_output.strip()
                else (cmd_output.strip() or decision.body.strip() or f"$ {cmd_str} (exit {exit_code})")
            )
            cmds_path = self._append_jsonl(
                "commands.jsonl",
                {
                    "created_at": now,
                    "title": label,
                    "command": cmd_str,
                    "exit_code": exit_code,
                    "output": combined_out,
                    "source_app": source_app,
                },
            )
            self._notify(f"ClipAgent: {label}", combined_out[:100])
            result = ActionResult(
                executed=True,
                status="executed_command",
                intent=decision.intent,
                detail=f"Executed `{cmd_str}` (exit {exit_code}): {combined_out[:120]}",
                metadata={
                    "commands_file": str(cmds_path),
                    "command": cmd_str,
                    "exit_code": exit_code,
                    "output": combined_out,
                },
            )
        elif decision.intent == IntentType.CHAT_REPLY:
            reply_text = (decision.body or decision.summary or "").strip()
            label = decision.title.strip() or reply_text[:60] or "Chat reply"
            replies_path = self._append_jsonl(
                "replies.jsonl",
                {
                    "created_at": now,
                    "reply": reply_text,
                    "source_app": source_app,
                },
            )
            if reply_text:
                if self._on_self_write is not None:
                    self._on_self_write(reply_text)
                if self._macos_integrations or self._clipboard_writer is not default_clipboard_writer:
                    self._clipboard_writer(reply_text)
            self._notify("ClipAgent: Reply Copied — Press Cmd+V", reply_text[:100])
            result = ActionResult(
                executed=True,
                status="copied_chat_reply",
                intent=decision.intent,
                detail=f"Copied chat reply to clipboard — press Cmd+V ({replies_path})",
                metadata={"replies_file": str(replies_path), "reply": reply_text},
            )
        elif decision.intent == IntentType.EMAIL_DRAFT:
            result = self._stage_email_draft(decision, send_immediately=False)
            label = decision.subject or decision.recipient
        elif decision.intent == IntentType.TODO_TASK:
            title = decision.title or decision.summary or "Clipboard Task"
            label = title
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
            label = decision.title or "Clipped note"
            note_content = decision.body or decision.summary or label
            self._state_dir.mkdir(parents=True, exist_ok=True)
            notes_path = self._state_dir / "notes.md"
            with notes_path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n## {now} ({source_app})\n{note_content}\n")

            obsidian_file = ""
            if self._note_target in {"obsidian", "both"} and self._obsidian_vault.strip():
                vault_root = Path(self._obsidian_vault.strip()).expanduser()
                vault_root.mkdir(parents=True, exist_ok=True)
                slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", label.strip()).strip("-")[:48] or "clipagent-note"
                obs_target = vault_root / f"{slug}.md"
                with obs_target.open("a", encoding="utf-8") as vfh:
                    vfh.write(f"# {label}\n\n*Clipped from {source_app} at {now}*\n\n{note_content}\n")
                obsidian_file = str(obs_target)

            if self._macos_integrations and self._note_target in {"apple-notes", "both"}:
                esc_title = escape_applescript_string(label)
                esc_body = escape_applescript_string(f"<h1>{label}</h1><p>{note_content}</p>")
                notes_script = (
                    'tell application "Notes"\n'
                    f'  make new note at folder "Notes" with properties {{name:"{esc_title}", body:"{esc_body}"}}\n'
                    "end tell"
                )
                self._runner(["/usr/bin/osascript", "-e", notes_script])

            self._notify("ClipAgent: Saved Note", label)
            result = ActionResult(
                executed=True,
                status="saved_note",
                intent=decision.intent,
                detail=f"Saved note to {obsidian_file or notes_path}",
                metadata={"notes_file": str(notes_path), "obsidian_file": obsidian_file, "target": self._note_target},
            )

        self._append_jsonl(
            "audit.jsonl",
            {
                "timestamp": now,
                "source_app": source_app,
                "intent": decision.intent.value,
                "status": result.status,
                "label": label,
            },
        )
        return result

    def undo_last_action(self) -> ActionResult:
        audit_entry = self._pop_last_jsonl("audit.jsonl")
        if audit_entry is None:
            return ActionResult(
                executed=False,
                status="nothing_to_undo",
                intent=IntentType.IGNORE,
                detail="No recorded ClipAgent actions to undo.",
            )

        status = str(audit_entry.get("status") or "")
        label = str(audit_entry.get("label") or status)

        if status == "created_todo":
            popped = self._pop_last_jsonl("todos.jsonl")
            todo_title = str((popped or {}).get("title") or label)
            if self._macos_integrations and todo_title:
                esc_title = escape_applescript_string(todo_title)
                script = (
                    'tell application "Reminders"\n'
                    "  tell default list\n"
                    f'    delete (every reminder whose name is "{esc_title}")\n'
                    "  end tell\n"
                    "end tell"
                )
                self._runner(["/usr/bin/osascript", "-e", script])
            label = todo_title
        elif status == "staged_email_draft":
            popped = self._pop_last_jsonl("drafts.jsonl")
            label = str((popped or {}).get("subject") or label)
        elif status == "copied_chat_reply":
            popped = self._pop_last_jsonl("replies.jsonl")
            label = str((popped or {}).get("reply") or label)[:50]
        elif status == "created_issue_ticket":
            popped = self._pop_last_jsonl("issues.jsonl")
            label = str((popped or {}).get("title") or label)
        elif status == "scheduled_calendar_item":
            popped = self._pop_last_jsonl("calendar_inbox.jsonl")
            cal_title = str((popped or {}).get("title") or label)
            if self._macos_integrations and cal_title:
                esc_title = escape_applescript_string(cal_title)
                script = (
                    'tell application "Calendar"\n'
                    "  if (count of calendars) > 0 then\n"
                    "    tell item 1 of calendars\n"
                    f'      delete (every event whose summary is "{esc_title}")\n'
                    "    end tell\n"
                    "  end if\n"
                    "end tell"
                )
                self._runner(["/usr/bin/osascript", "-e", script])
            label = cal_title
        elif status == "saved_note":
            notes_path = self._state_dir / "notes.md"
            if notes_path.is_file():
                raw = notes_path.read_text(encoding="utf-8")
                idx = raw.rfind("\n## ")
                if idx != -1:
                    notes_path.write_text(raw[:idx], encoding="utf-8")

        self._notify("ClipAgent: Undid Action", label)
        return ActionResult(
            executed=True,
            status="undone",
            intent=IntentType.IGNORE,
            detail=f"Undid {status}: {label}",
        )
