from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable

from clipagent.integrations import (
    build_apple_calendar_script,
    build_gmail_compose_url,
    build_google_calendar_url,
    extract_first_email,
    parse_event_window,
    resolve_local_attachment,
)
from clipagent.models import ActionResult, IntentType, RouteDecision
from clipagent.settings import VALID_CALENDAR_TARGETS, default_state_dir

CommandRunner = Callable[[list[str]], tuple[int, str]]
ClipboardWriter = Callable[[str], None]
SelfWriteHook = Callable[[str], None]

_UNSAFE_COMMAND_RE = re.compile(
    r"(?:\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(?:/|~|\$HOME)(?:\s|$))"
    r"|(?:\bmkfs\b)|(?:\bdd\s+if=)|(?:\bshutdown\b)|(?:\breboot\b)|(?::\(\)\s*\{)"
)

_SENSITIVE_COMMAND_RE = re.compile(
    r"(?:\b(?:rm|rmdir|mv|shred|unlink|kill|killall|pkill|sudo|chmod|chown|chgrp|launchctl)\b)"
    r"|(?:\bgit\s+(?:push|reset|clean|rebase|checkout\s+--|restore\b|branch\s+-[dD]))"
    r"|(?:\b(?:brew|pip|pip3|npm|pnpm|yarn|cargo|gem)\s+(?:install|uninstall|remove|upgrade))"
    r"|(?:\bdefaults\s+(?:write|delete)\b)"
    r"|(?:\btee\b)"
    r"|(?:(?:^|[\s;|&)])>>?\s*(?!/dev/null\b)[~./a-zA-Z0-9_$-])"
)


def is_unsafe_shell_command(cmd: str) -> bool:
    return bool(_UNSAFE_COMMAND_RE.search(cmd.strip()))


def requires_shell_confirmation(cmd: str) -> bool:
    cleaned = cmd.strip()
    if not cleaned or is_unsafe_shell_command(cleaned):
        return False
    scrubbed = re.sub(r"(?:[12&]?>\s*/dev/null|2>&1)", " ", cleaned)
    return bool(_SENSITIVE_COMMAND_RE.search(scrubbed))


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


class ActionExecutor:
    """Lean executor for Answer, Timed Reminders, Calendar Events, Clipboard Reply, and Argon Commands."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        command_runner: CommandRunner = default_command_runner,
        notification_hook: Callable[[str, str], None] | None = None,
        clipboard_writer: ClipboardWriter | None = None,
        on_self_write: SelfWriteHook | None = None,
        calendar_target: str | None = None,
        attachment_search_dirs: Sequence[Path] | None = None,
        macos_integrations: bool = True,
        suppress_os_notifications: bool = False,
        dry_run: bool = False,
    ) -> None:
        self._state_dir = (state_dir or default_state_dir()).expanduser()
        self._runner = command_runner
        self._notification_hook = notification_hook
        self._suppress_os_notifications = suppress_os_notifications
        self._clipboard_writer = clipboard_writer or default_clipboard_writer
        self._on_self_write = on_self_write
        self._attachment_search_dirs = list(attachment_search_dirs) if attachment_search_dirs is not None else None
        self._macos_integrations = macos_integrations
        self._dry_run = dry_run

        raw_cal = (calendar_target or os.environ.get("CLIPAGENT_CALENDAR_TARGET") or "apple-calendar").lower()
        self._calendar_target = raw_cal if raw_cal in VALID_CALENDAR_TARGETS else "apple-calendar"

    def set_targets(self, *, calendar_target: str | None = None) -> None:
        if calendar_target and calendar_target in VALID_CALENDAR_TARGETS:
            self._calendar_target = calendar_target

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
        if self._dry_run or self._suppress_os_notifications or self._notification_hook is None:
            return
        self._notification_hook(title[:80], subtitle[:140])

    def execute(
        self,
        decision: RouteDecision,
        *,
        source_app: str = "Unknown",
    ) -> ActionResult:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()

        if decision.intent == IntentType.IGNORE:
            return ActionResult(
                executed=False,
                status="ignored",
                intent=IntentType.IGNORE,
                detail=decision.reasoning or "No action needed",
            )

        if self._dry_run:
            return ActionResult(
                executed=False,
                status="dry_run",
                intent=decision.intent,
                detail=(
                    f"[DRY RUN] Would handle {decision.intent.value}: "
                    f"{decision.title or decision.summary or decision.body[:60]}"
                ),
            )

        if decision.intent == IntentType.ANSWER:
            answer_text = (decision.body or decision.summary or "").strip()
            label = decision.title.strip() or "Explanation"
            answers_path = self._append_jsonl(
                "answers.jsonl",
                {
                    "created_at": now,
                    "title": label,
                    "answer": answer_text,
                    "source_app": source_app,
                },
            )
            result = ActionResult(
                executed=True,
                status="answered",
                intent=decision.intent,
                detail=f"{label}: {answer_text[:120]}",
                metadata={"answers_file": str(answers_path), "answer": answer_text},
            )

        elif decision.intent == IntentType.TODO_TASK:
            title = decision.title or decision.summary or "Reminder"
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
                esc_body = escape_applescript_string(decision.summary or decision.body or "")
                due_prop = ""
                if decision.due_date.strip():
                    start_dt, _ = parse_event_window(decision.due_date, now=now_dt)
                    offset_sec = max(60, int((start_dt - now_dt).total_seconds()))
                    due_prop = f", remind me date:((current date) + {offset_sec})"
                script = (
                    'tell application "Reminders"\n'
                    "  tell default list\n"
                    f'    make new reminder with properties {{name:"{esc_title}", body:"{esc_body}"{due_prop}}}\n'
                    "  end tell\n"
                    "end tell"
                )
                self._runner(["/usr/bin/osascript", "-e", script])
            self._notify("Tori: Added Reminder", title)
            result = ActionResult(
                executed=True,
                status="created_todo",
                intent=decision.intent,
                detail=f"Added reminder '{title}' ({todos_path})",
                metadata={"todos_file": str(todos_path)},
            )

        elif decision.intent == IntentType.CALENDAR_EVENT:
            title = decision.title or decision.summary or "Scheduled Event"
            label = title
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
            self._notify("Tori: Event Scheduled", title)
            result = ActionResult(
                executed=True,
                status="scheduled_calendar_item",
                intent=decision.intent,
                detail=f"Scheduled event '{title}' via {self._calendar_target} ({path})",
                metadata={"calendar_file": str(path), "target": self._calendar_target, "gcal_url": gcal_url},
            )

        elif decision.intent == IntentType.CHAT_REPLY:
            reply_text = (decision.body or decision.summary or "").strip()
            label = decision.title.strip() or reply_text[:60] or "Drafted text"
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
            self._notify("Tori: Copied — Press Cmd+V", reply_text[:100])
            result = ActionResult(
                executed=True,
                status="copied_chat_reply",
                intent=decision.intent,
                detail=f"Copied response to clipboard — press Cmd+V ({replies_path})",
                metadata={"replies_file": str(replies_path), "reply": reply_text},
            )

        elif decision.intent == IntentType.GMAIL_COMPOSE:
            recipient = decision.recipient.strip() or extract_first_email(
                f"{decision.summary}\n{decision.body}"
            )
            subject = decision.title.strip() or "Following up"
            email_body = (decision.body or decision.summary).strip()
            att_path = decision.attachment_path.strip()
            att_query = decision.attachment_query.strip()
            matched_file = (
                resolve_local_attachment(
                    attachment_path=att_path,
                    attachment_query=att_query,
                    search_dirs=self._attachment_search_dirs,
                )
                if (att_path or att_query)
                else None
            )
            gmail_url = build_gmail_compose_url(
                to=recipient,
                subject=subject,
                body=email_body,
            )
            label = f"{recipient or 'Gmail'}: {subject}"[:80]
            emails_path = self._append_jsonl(
                "emails.jsonl",
                {
                    "created_at": now,
                    "recipient": recipient,
                    "subject": subject,
                    "body": email_body,
                    "attachment_path": att_path,
                    "attachment_query": att_query,
                    "matched_file": str(matched_file) if matched_file else "",
                    "gmail_url": gmail_url,
                    "source_app": source_app,
                },
            )
            if self._macos_integrations:
                if matched_file is not None:
                    self._runner(["/usr/bin/open", "-R", str(matched_file)])
                self._runner(["/usr/bin/open", gmail_url])
            notif_sub = (
                f"To {recipient} · Revealed {matched_file.name}"
                if matched_file is not None and recipient
                else (f"Revealed {matched_file.name}" if matched_file is not None else (recipient or subject))
            )
            self._notify("Tori: Gmail Draft Opened", notif_sub)
            result = ActionResult(
                executed=True,
                status="opened_gmail_compose",
                intent=decision.intent,
                detail=(
                    f"Opened Gmail draft to {recipient or 'recipient'}"
                    + (f" and revealed {matched_file.name}" if matched_file is not None else "")
                ),
                metadata={
                    "emails_file": str(emails_path),
                    "gmail_url": gmail_url,
                    "recipient": recipient,
                    "subject": subject,
                    "body": email_body,
                    "attachment_path": att_path,
                    "attachment_query": att_query,
                    "matched_file": str(matched_file) if matched_file else "",
                },
            )

        else:  # IntentType.RUN_COMMAND
            result = self.execute_command_step(decision, source_app=source_app, notify=True)
            if not result.executed:
                return result
            label = decision.title.strip() or (decision.command or "")[:60] or "Shell Command"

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

    def execute_command_step(
        self,
        decision: RouteDecision,
        *,
        source_app: str = "macOS",
        notify: bool = False,
        pause_on_sensitive: bool = False,
    ) -> ActionResult:
        now = datetime.now(timezone.utc).isoformat()
        cmd_str = (decision.command or decision.body or "").strip()
        label = decision.title.strip() or cmd_str[:60] or "Shell Command"
        if is_unsafe_shell_command(cmd_str):
            return ActionResult(
                executed=False,
                status="blocked_unsafe_command",
                intent=decision.intent,
                detail=f"Blocked unsafe command: `{cmd_str}`",
            )
        if pause_on_sensitive and requires_shell_confirmation(cmd_str):
            return ActionResult(
                executed=False,
                status="awaiting_command_approval",
                intent=decision.intent,
                requires_approval=True,
                detail=f"Awaiting confirmation to run `{cmd_str}`",
                metadata={
                    "command": cmd_str,
                    "title": label,
                    "reasoning": decision.reasoning.strip(),
                },
            )
        exit_code = 0
        cmd_output = ""
        if cmd_str and not self._dry_run:
            exit_code, cmd_output = self._runner(["/bin/zsh", "-lc", cmd_str])
        raw_out = cmd_output.strip()
        display_out = raw_out or f"$ {cmd_str} (exit {exit_code})"
        cmds_path = self._append_jsonl(
            "commands.jsonl",
            {
                "created_at": now,
                "title": label,
                "command": cmd_str,
                "exit_code": exit_code,
                "output": display_out,
                "source_app": source_app,
            },
        )
        if notify:
            self._notify(f"Tori: {label}", display_out[:100])
        return ActionResult(
            executed=True,
            status="executed_command",
            intent=decision.intent,
            detail=f"Executed `{cmd_str}` (exit {exit_code}): {display_out[:120]}",
            metadata={
                "commands_file": str(cmds_path),
                "command": cmd_str,
                "exit_code": exit_code,
                "raw_output": raw_out,
                "output": display_out,
            },
        )

    def record_command_audit(
        self,
        decision: RouteDecision,
        result: ActionResult,
        *,
        source_app: str = "macOS",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        label = decision.title.strip() or (decision.command or "")[:60] or "Shell Command"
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

    def undo_last_action(self) -> ActionResult:
        audit_entry = self._pop_last_jsonl("audit.jsonl")
        if audit_entry is None:
            return ActionResult(
                executed=False,
                status="nothing_to_undo",
                intent=IntentType.IGNORE,
                detail="No recorded Tori actions to undo.",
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
        elif status == "copied_chat_reply":
            popped = self._pop_last_jsonl("replies.jsonl")
            label = str((popped or {}).get("reply") or label)[:50]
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

        self._notify("Tori: Undid Action", label)
        return ActionResult(
            executed=True,
            status="undone",
            intent=IntentType.IGNORE,
            detail=f"Undid {status}: {label}",
        )
