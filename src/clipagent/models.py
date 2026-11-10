from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class IntentType(str, Enum):
    EMAIL_DRAFT = "email_draft"
    EMAIL_SEND = "email_send"
    CHAT_REPLY = "chat_reply"
    TODO_TASK = "todo_task"
    CALENDAR_EVENT = "calendar_event"
    ISSUE_TICKET = "issue_ticket"
    RUN_COMMAND = "run_command"
    NOTE = "note"
    IGNORE = "ignore"


@dataclass(frozen=True)
class ClipboardSnapshot:
    change_count: int
    text: str
    types: tuple[str, ...] = ()
    frontmost_app: str = "Unknown"
    bundle_id: str = ""
    timestamp: float = 0.0
    image_path: str = ""
    image_mime_type: str = ""
    ocr_text: str = ""

    @property
    def has_image(self) -> bool:
        return bool(self.image_path)


@dataclass(frozen=True)
class GateVerdict:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class EnrichedEvent:
    snapshot: ClipboardSnapshot
    screen_context: str = ""
    trigger_mode: str = "single_copy"
    profile_context: str = ""


@dataclass(frozen=True)
class RouteDecision:
    intent: IntentType
    confidence: float
    reasoning: str
    title: str = ""
    summary: str = ""
    recipient: str = ""
    subject: str = ""
    body: str = ""
    due_date: str = ""
    command: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent.value,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "title": self.title,
            "summary": self.summary,
            "recipient": self.recipient,
            "subject": self.subject,
            "body": self.body,
            "due_date": self.due_date,
            "command": self.command,
        }


@dataclass(frozen=True)
class ActionResult:
    executed: bool
    status: str
    intent: IntentType
    detail: str
    requires_approval: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
