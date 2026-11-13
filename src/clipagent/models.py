from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class IntentType(str, Enum):
    ANSWER = "answer"
    TODO_TASK = "todo_task"
    CALENDAR_EVENT = "calendar_event"
    CHAT_REPLY = "chat_reply"
    GMAIL_COMPOSE = "gmail_compose"
    RUN_COMMAND = "run_command"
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
    file_paths: tuple[str, ...] = ()

    @property
    def has_image(self) -> bool:
        return bool(self.image_path)

    @property
    def has_files(self) -> bool:
        return bool(self.file_paths)


@dataclass(frozen=True)
class GateVerdict:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class EnrichedEvent:
    snapshot: ClipboardSnapshot
    trigger_mode: str = "single_copy"


@dataclass(frozen=True)
class RouteDecision:
    intent: IntentType
    confidence: float
    reasoning: str = ""
    title: str = ""
    summary: str = ""
    body: str = ""
    due_date: str = ""
    recipient: str = ""
    attachment_path: str = ""
    attachment_query: str = ""
    command: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent.value,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "title": self.title,
            "summary": self.summary,
            "body": self.body,
            "due_date": self.due_date,
            "recipient": self.recipient,
            "attachment_path": self.attachment_path,
            "attachment_query": self.attachment_query,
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
