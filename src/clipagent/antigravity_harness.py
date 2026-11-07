from __future__ import annotations

import asyncio
import importlib.util
import os
from typing import Any, Awaitable, Callable, Mapping

from clipagent.actions import ActionExecutor, default_macos_hud_approval
from clipagent.clipboard import ClipboardTracker
from clipagent.context import ScreenpipeContextStitcher
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import IntentType, RouteDecision
from clipagent.router import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_VERTEX_LOCATION,
    DEFAULT_VERTEX_PROJECT,
    format_router_prompt,
    has_vertex_adc_file,
)

HARNESS_SYSTEM_INSTRUCTIONS = """You are ClipAgent, a background macOS clipboard action harness.
When you receive a copied snippet (plus active app and optional Screenpipe context):
1. If it is code, random prose, or non-actionable text, reply briefly with 'IGNORED' and call NO tools.
2. If it is a task, reminder, or follow-up item, call `create_todo_task` (or Todoist MCP `create_task` if enabled).
3. If it needs an email reply or follow-up, call `stage_email_draft` by default.
4. Call `send_email_approved` ONLY when the copied snippet explicitly asks to send the email immediately.
5. Use Screenpipe context when recipient email or thread subject is ambiguous."""


def is_antigravity_sdk_installed() -> bool:
    try:
        return importlib.util.find_spec("google.antigravity") is not None
    except ModuleNotFoundError:
        return False


def validate_antigravity_readiness(
    *,
    mode: str = "vertex",
    env: Mapping[str, str] | None = None,
    litert_model_path: str | None = None,
) -> tuple[bool, str]:
    environ = env if env is not None else os.environ
    if mode == "gemini" and not environ.get("GEMINI_API_KEY"):
        return (
            False,
            "GEMINI_API_KEY is missing. Create one at https://aistudio.google.com/app/api-keys "
            "and export GEMINI_API_KEY='...', or run in Vertex/local mode (--ag-mode vertex / ollama / litert).",
        )
    if mode == "vertex" and not (environ.get("GEMINI_API_KEY") or has_vertex_adc_file()):
        return (
            False,
            "Vertex AI requires either `gcloud auth application-default login` or a Vertex Express GEMINI_API_KEY.",
        )
    if mode == "litert":
        resolved = os.path.expanduser(
            litert_model_path or "~/.litert-lm/models/gemma4-26b/model.litertlm"
        )
        if not os.path.isfile(resolved):
            return (
                False,
                f"LiteRT model not found at {resolved}. Import Gemma 4 with `litert-lm import`.",
            )
    if not is_antigravity_sdk_installed():
        return (
            False,
            "Package `google-antigravity` is not installed in this Python environment. "
            "Install via `pip install 'clipagent[antigravity]'` (or use `--backend ollama` / `gemini` / `rules`).",
        )
    return (True, f"Google Antigravity SDK ready (mode={mode}).")


async def dispatch_clipboard_poll_to_agent(
    send_fn: Callable[[str], Awaitable[Any]],
    tracker: ClipboardTracker,
    gatekeeper: Gatekeeper,
    stitcher: ScreenpipeContextStitcher,
) -> bool:
    """Single poll step: reads clipboard, filters locally, stitches Screenpipe, and wakes agent."""
    polled = tracker.poll()
    if polled is None:
        return False

    snapshot, trigger_mode = polled
    verdict = gatekeeper.evaluate(snapshot)
    if not verdict.allowed:
        return False

    enriched = stitcher.enrich(snapshot, trigger_mode=trigger_mode)
    await send_fn(format_router_prompt(enriched))
    return True


def build_harness_blueprint(
    *,
    mode: str = "vertex",
    model: str = DEFAULT_GEMINI_MODEL,
    vertex_project: str = DEFAULT_VERTEX_PROJECT,
    vertex_location: str = DEFAULT_VERTEX_LOCATION,
    ollama_model: str = "gemma4:26b",
    ollama_base_url: str = "http://127.0.0.1:11434/v1",
    litert_model_path: str = "~/.litert-lm/models/gemma4-26b/model.litertlm",
    enable_screenpipe_mcp: bool = True,
    todoist_token: str = "",
) -> dict[str, Any]:
    """Declarative representation of the Antigravity harness configuration and policies."""
    mcp_servers: list[dict[str, Any]] = []
    if enable_screenpipe_mcp:
        mcp_servers.append(
            {
                "name": "screenpipe",
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@screenpipe/mcp"],
            }
        )
    if todoist_token:
        mcp_servers.append(
            {
                "name": "todoist",
                "transport": "http",
                "url": "https://ai.todoist.net/mcp",
            }
        )

    return {
        "mode": mode,
        "model": model,
        "vertex_project": vertex_project,
        "vertex_location": vertex_location,
        "ollama_model": ollama_model,
        "ollama_base_url": ollama_base_url,
        "litert_model_path": os.path.expanduser(litert_model_path),
        "default_policy": "deny_all",
        "auto_allowed_tools": [
            "create_todo_task",
            "stage_email_draft",
            "save_clipped_note",
        ],
        "ask_user_tools": [
            "send_email_approved",
        ],
        "mcp_servers": mcp_servers,
    }


def make_harness_tools(executor: ActionExecutor) -> list[Callable[..., str]]:
    """Builds custom Python function tools exposed to the Google Antigravity Agent."""

    def create_todo_task(title: str, summary: str = "", due_date: str = "") -> str:
        """Creates a local and macOS Reminders To-Do item from an actionable copied message.

        Args:
            title: Concise task title.
            summary: Supporting details from the copied text.
            due_date: Optional deadline or date hint.
        """
        res = executor.execute(
            RouteDecision(
                intent=IntentType.TODO_TASK,
                confidence=1.0,
                reasoning="Created by Antigravity harness tool",
                title=title,
                summary=summary,
                due_date=due_date,
            )
        )
        return res.detail

    def stage_email_draft(recipient: str, subject: str, body: str) -> str:
        """Stages an unsent email draft in Apple Mail and ~/.clipagent/drafts.jsonl.

        Args:
            recipient: Email address of the recipient (or empty if unknown).
            subject: Subject line for the draft.
            body: Full body of the drafted email.
        """
        res = executor.execute(
            RouteDecision(
                intent=IntentType.EMAIL_DRAFT,
                confidence=1.0,
                reasoning="Draft staged by Antigravity harness tool",
                recipient=recipient,
                subject=subject,
                body=body,
            )
        )
        return res.detail

    def send_email_approved(recipient: str, subject: str, body: str) -> str:
        """Sends an email after human confirmation via the safety policy / macOS HUD gate.

        Args:
            recipient: Email address of the recipient.
            subject: Email subject line.
            body: Full email body.
        """
        res = executor.execute(
            RouteDecision(
                intent=IntentType.EMAIL_SEND,
                confidence=1.0,
                reasoning="Approved email send",
                recipient=recipient,
                subject=subject,
                body=body,
            )
        )
        return res.detail

    def save_clipped_note(title: str, body: str) -> str:
        """Saves a structured note to ~/.clipagent/notes.md.

        Args:
            title: Short note heading.
            body: Note content.
        """
        res = executor.execute(
            RouteDecision(
                intent=IntentType.NOTE,
                confidence=1.0,
                reasoning="Saved note via Antigravity harness tool",
                title=title,
                body=body,
            )
        )
        return res.detail

    return [create_todo_task, stage_email_draft, send_email_approved, save_clipped_note]


async def run_antigravity_daemon(
    *,
    tracker: ClipboardTracker,
    gatekeeper: Gatekeeper,
    stitcher: ScreenpipeContextStitcher,
    executor: ActionExecutor,
    mode: str = "gemini",
    ollama_model: str = "gemma4:26b",
    enable_screenpipe_mcp: bool = False,
    todoist_token: str = "",
    poll_interval: float = 0.35,
) -> None:
    """Runs the live Google Antigravity SDK agent loop with background clipboard triggers."""
    ready, msg = validate_antigravity_readiness(mode=mode)
    if not ready:
        raise RuntimeError(msg)

    from google.antigravity import (  # type: ignore[import-not-found]
        Agent,
        LiteRTAgentConfig,
        LocalAgentConfig,
        LocalOpenAIAgentConfig,
        types,
    )
    from google.antigravity.hooks import policy  # type: ignore[import-not-found]
    from google.antigravity.triggers import TriggerContext  # type: ignore[import-not-found]

    async def clipboard_trigger(ctx: TriggerContext) -> None:
        while True:
            await dispatch_clipboard_poll_to_agent(ctx.send, tracker, gatekeeper, stitcher)
            await asyncio.sleep(poll_interval)

    async def hud_policy_handler(tool_call: Any) -> bool:
        args = getattr(tool_call, "arguments", {}) or {}
        dec = RouteDecision(
            intent=IntentType.EMAIL_SEND,
            confidence=1.0,
            reasoning="Antigravity policy.ask_user confirmation",
            recipient=str(args.get("recipient", "")),
            subject=str(args.get("subject", "")),
            body=str(args.get("body", "")),
        )
        return default_macos_hud_approval(dec) == "approve"

    tools = make_harness_tools(executor)
    mcp_servers: list[Any] = []
    policies: list[Any] = [
        policy.deny_all(),
        policy.allow("create_todo_task"),
        policy.allow("stage_email_draft"),
        policy.allow("save_clipped_note"),
        policy.ask_user("send_email_approved", handler=hud_policy_handler),
    ]

    if enable_screenpipe_mcp:
        sp_server = types.McpStdioServer(
            name="screenpipe",
            command="npx",
            args=["-y", "@screenpipe/mcp"],
        )
        mcp_servers.append(sp_server)
        policies.append(policy.allow(sp_server))

    if todoist_token:
        td_server = types.McpStreamableHttpServer(
            name="todoist",
            url="https://ai.todoist.net/mcp",
            headers={"Authorization": f"Bearer {todoist_token}"},
        )
        mcp_servers.append(td_server)
        policies.append(policy.allow(td_server))

    common_kwargs: dict[str, Any] = {
        "system_instructions": HARNESS_SYSTEM_INSTRUCTIONS,
        "tools": tools,
        "mcp_servers": mcp_servers,
        "policies": policies,
        "triggers": [clipboard_trigger],
        "compaction_config": types.CompactionConfig(token_threshold=40_000),
    }

    if mode == "ollama":
        config = LocalOpenAIAgentConfig(
            model=ollama_model,
            base_url="http://127.0.0.1:11434/v1",
            **common_kwargs,
        ).lightweight()
    elif mode == "litert":
        config = LiteRTAgentConfig(
            model_path=os.path.expanduser("~/.litert-lm/models/gemma4-26b/model.litertlm"),
            **common_kwargs,
        )
    elif mode == "vertex":
        target_model = os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        if has_vertex_adc_file():
            config = LocalAgentConfig(
                model=target_model,
                vertex=True,
                project=os.environ.get("GOOGLE_CLOUD_PROJECT") or DEFAULT_VERTEX_PROJECT,
                location=os.environ.get("GOOGLE_CLOUD_LOCATION") or DEFAULT_VERTEX_LOCATION,
                **common_kwargs,
            )
        else:
            config = LocalAgentConfig(
                model=target_model,
                vertex=True,
                api_key=os.environ.get("GEMINI_API_KEY"),
                **common_kwargs,
            )
    else:
        config = LocalAgentConfig(
            model=os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
            **common_kwargs,
        )

    async with Agent(config=config):
        await asyncio.Event().wait()
