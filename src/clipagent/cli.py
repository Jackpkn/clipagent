from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import signal
import socket
import sys
import threading
import time
from typing import Any, Callable
import urllib.parse
import urllib.request

from clipagent.actions import ActionExecutor
from clipagent.appbundle import build_companion_app_bundle, build_companion_dmg
from clipagent.autofill import AutofillIPCDispatcher, AutofillStore
from clipagent.autostart import (
    default_installed_or_local_app,
    disable_autostart,
    enable_autostart,
    install_tori_app,
    is_autostart_enabled,
    uninstall_tori_app,
)
from clipagent.clipboard import ClipboardTracker, MacOSPasteboardProbe, default_probe_binary_path
from clipagent.companion_ipc import (
    CompanionIPCServer,
    ConversationMemory,
    PendingCommandSession,
    build_copy_nudge_event,
    execute_agentic_route,
    format_done_event,
    format_watch_alert_event,
    resume_pending_command,
    run_inline_prompt,
)
from clipagent.env import load_dotenv_file, load_project_env, mask_api_key, upsert_dotenv_vars
from clipagent.gatekeeper import Gatekeeper
from clipagent.memory_client import MemoryClient
from clipagent.models import ActionResult, ClipboardSnapshot, EnrichedEvent, RouteDecision
from clipagent.router import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_VERTEX_PROJECT,
    GeminiRouterBackend,
    IntentRouter,
    RequestCancelledError,
    OllamaRouterBackend,
    RouterBackend,
    RuleBasedRouterBackend,
    VertexRouterBackend,
    has_vertex_adc_file,
)
from clipagent.settings import (
    DEFAULT_STATE_DIR_STR,
    default_state_dir,
    load_user_settings,
    migrate_legacy_state_dir_if_needed,
    save_user_settings,
    settings_file_path,
)


def _probe_http(url: str, timeout: float = 0.4) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except Exception:
        return False


def _probe_json(url: str, timeout: float = 0.4) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 500:
                payload = json.loads(resp.read().decode("utf-8"))
                return payload if isinstance(payload, dict) else None
    except Exception:
        return None
    return None


def select_backend(
    name: str,
    *,
    model: str | None = None,
    ollama_model: str = "gemma4:26b",
) -> RouterBackend:
    if name == "rules":
        return RuleBasedRouterBackend()
    if name == "vertex":
        return VertexRouterBackend(model=model)
    if name == "gemini":
        return GeminiRouterBackend(model=model)
    if name == "ollama":
        return OllamaRouterBackend(model=ollama_model)

    api_key = os.environ.get("GEMINI_API_KEY", "")
    use_vertex = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true", "yes"}
    if use_vertex or api_key.startswith("AQ.") or has_vertex_adc_file():
        return VertexRouterBackend(model=model)
    if api_key:
        return GeminiRouterBackend(model=model)
    if _probe_http("http://127.0.0.1:11434/api/tags"):
        return OllamaRouterBackend(model=ollama_model)
    return RuleBasedRouterBackend()


def _resolve_runtime_settings(
    state_dir: Path,
    calendar_flag: str | None = None,
) -> dict[str, Any]:
    cfg = load_user_settings(state_dir)
    cal_t = (
        calendar_flag
        if calendar_flag and calendar_flag != "auto"
        else (os.environ.get("CLIPAGENT_CALENDAR_TARGET") or cfg["calendar_target"])
    )
    return {
        "calendar_target": cal_t,
        "paused": bool(cfg["paused"]),
        "ignored_apps": list(cfg.get("ignored_apps", [])),
        "preferred_backend": str(cfg.get("preferred_backend") or "auto"),
        "preferred_model": str(cfg.get("preferred_model") or ""),
    }


def collect_doctor_report(state_dir: Path | None = None) -> dict[str, Any]:
    root = (state_dir or default_state_dir()).expanduser()
    probe_bin = default_probe_binary_path()
    api_key = os.environ.get("GEMINI_API_KEY", "")
    vertex_adc = has_vertex_adc_file()
    vertex_ready = bool(vertex_adc or api_key.startswith("AQ."))
    active_model = os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    rt = _resolve_runtime_settings(root)
    pime_host = os.environ.get("PIME_API_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if pime_host in {"0.0.0.0", "::"}:
        pime_host = "127.0.0.1"
    pime_port = os.environ.get("PIME_API_PORT", "8420").strip() or "8420"
    pime_url = f"http://{pime_host}:{pime_port}"
    pime_health = _probe_json(f"{pime_url}/v1/health")
    return {
        "native_clipprobe": probe_bin.is_file(),
        "native_clipprobe_path": str(probe_bin),
        "default_model": active_model,
        "vertex_ready": vertex_ready,
        "vertex_adc_present": vertex_adc,
        "vertex_project": os.environ.get("GOOGLE_CLOUD_PROJECT") or DEFAULT_VERTEX_PROJECT,
        "gemini_api_key_set": bool(api_key),
        "calendar_target": rt["calendar_target"],
        "paused": rt["paused"],
        "ignored_apps": rt["ignored_apps"],
        "autostart": is_autostart_enabled(),
        "installed_app": Path("/Applications/Tori.app").is_dir(),
        "ollama_binary": shutil.which("ollama")
        or ("/opt/homebrew/bin/ollama" if Path("/opt/homebrew/bin/ollama").is_file() else None),
        "ollama_server_reachable": _probe_http("http://127.0.0.1:11434/api/tags"),
        "pime_brain_url": pime_url,
        "pime_brain_reachable": bool(pime_health and pime_health.get("status") == "healthy"),
        "pime_events_count": pime_health.get("events_count") if pime_health else None,
        "pime_memories_count": pime_health.get("memories_count") if pime_health else None,
        "osascript_available": Path("/usr/bin/osascript").is_file(),
        "ready_for_zero_setup": True,
    }


def _effective_memory_client(
    memory_client: MemoryClient | None,
    *,
    paused: bool,
) -> MemoryClient | None:
    return None if paused else memory_client


logger = logging.getLogger("clipagent.cli")


def poll_and_broadcast_watch_alerts(
    memory_client: MemoryClient | None,
    ipc: CompanionIPCServer | None,
    *,
    active_watch_ids: set[str],
    paused: bool = False,
) -> list[dict[str, Any]]:
    """Polls pending PIME watch notifications and broadcasts new watch_alert events over IPC.

    Deduplicates strictly against active_watch_ids so repeated polls for the same
    pending alert do not re-broadcast or re-steal focus.
    """
    if paused or memory_client is None or ipc is None:
        return []

    try:
        notifications = memory_client.poll_notifications()
    except Exception as exc:
        logger.debug("Failed to poll PIME notifications: %s", exc)
        return []

    if not isinstance(notifications, list):
        return []

    broadcasted_events: list[dict[str, Any]] = []
    current_returned_ids: set[str] = set()

    for item in notifications:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "pending").strip().lower()
        if status != "pending":
            continue

        notif_id = str(
            item.get("notification_id")
            if item.get("notification_id") is not None
            else (item.get("id") or "")
        ).strip()
        if not notif_id:
            continue

        current_returned_ids.add(notif_id)
        if notif_id in active_watch_ids:
            continue

        active_watch_ids.add(notif_id)
        ev = format_watch_alert_event(item)
        try:
            ipc.broadcast(ev)
        except Exception as exc:
            logger.debug("Failed to broadcast watch_alert event: %s", exc)
        broadcasted_events.append(ev)

    # Review Focus #4: Guard against unbounded set growth on long-running daemons.
    # Only prune when set is excessively large (> 500), and only discard IDs
    # that are no longer present in current_returned_ids.
    if len(active_watch_ids) > 500:
        stale_ids = active_watch_ids - current_returned_ids
        excess = len(active_watch_ids) - 500
        for sid in list(stale_ids)[:excess]:
            active_watch_ids.discard(sid)

    return broadcasted_events


def handle_watch_alert_response_command(
    cmd: dict[str, Any],
    *,
    memory_client: MemoryClient | None,
    ipc: CompanionIPCServer | None,
    active_watch_ids: set[str],
) -> dict[str, Any] | None:
    """Handles watch_alert_response IPC command from Swift companion HUD.

    Executes user action feedback (confirm_goal, draft_plan, not_relevant, snooze_30d)
    via MemoryClient and broadcasts resulting done card/status pill.
    """
    notif_id = str(
        cmd.get("notification_id")
        if cmd.get("notification_id") is not None
        else (cmd.get("id") or "")
    ).strip()

    raw_intent = cmd.get("intent_id")
    intent_id = str(raw_intent).strip() if raw_intent is not None and str(raw_intent).strip() else None

    raw_loop = cmd.get("open_loop_id")
    open_loop_id = str(raw_loop).strip() if raw_loop is not None and str(raw_loop).strip() else None

    action = str(cmd.get("action") or "").strip()

    valid_actions = {"confirm_goal", "draft_plan", "not_relevant", "snooze_30d"}
    if not notif_id or action not in valid_actions:
        if ipc is not None:
            ipc.broadcast(
                {
                    "type": "done",
                    "status": "info",
                    "title": "Invalid alert action",
                    "subtitle": "Could not process response",
                    "body": "",
                    "can_undo": False,
                }
            )
        return None

    # Keep tracked in active_watch_ids so lag or re-delivery does not re-pop the card
    active_watch_ids.add(notif_id)

    res: dict[str, Any] | None = None
    if memory_client is not None:
        try:
            res = memory_client.respond_watch_alert(
                notification_id=notif_id,
                intent_id=intent_id,
                open_loop_id=open_loop_id,
                action=action,
            )
        except Exception as exc:
            logger.debug("respond_watch_alert error: %s", exc)
            res = None

    if action == "draft_plan":
        # Review Focus #5:
        # On success: broadcast done card with status="answered", non-empty body
        # containing Markdown [Open Draft](file://...) link + content.
        if isinstance(res, dict) and (res.get("draft_path") or res.get("content") or res.get("summary")):
            draft_path = str(res.get("draft_path") or "").strip()
            content = str(res.get("content") or "").strip()
            summary = str(res.get("summary") or "").strip()

            body_parts: list[str] = []
            if draft_path:
                draft_uri = f"file://{urllib.parse.quote(draft_path, safe='/:')}"
                body_parts.append(f"[Open Draft]({draft_uri})")
            if content:
                body_parts.append(content)
            elif summary and not draft_path:
                body_parts.append(summary)

            body = "\n\n".join(body_parts).strip()
            if not body and summary:
                body = summary
            if not body:
                body = "Action plan draft generated."

            subtitle = f"Saved to {Path(draft_path).name}" if draft_path else "Action plan ready"
            if ipc is not None:
                ipc.broadcast(
                    {
                        "type": "done",
                        "status": "answered",
                        "intent": "answer",
                        "title": "Action Plan Draft",
                        "subtitle": subtitle[:140],
                        "body": body[:12000],
                        "can_undo": False,
                    }
                )
            return res
        else:
            if ipc is not None:
                ipc.broadcast(
                    {
                        "type": "done",
                        "status": "info",
                        "title": "Could not draft action plan",
                        "subtitle": "PIME Brain offline or missing open loop",
                        "body": "",
                        "can_undo": False,
                    }
                )
            return None

    elif action in {"confirm_goal", "not_relevant", "snooze_30d"}:
        if isinstance(res, dict):
            if action == "confirm_goal":
                title = "Goal confirmed"
                subtitle = "Updated in PIME memory"
            elif action == "not_relevant":
                title = "Marked not relevant"
                subtitle = "Dismissed open loop alert"
            else:  # snooze_30d
                title = "Snoozed for 30 days"
                subtitle = "Will not alert on this goal for a month"

            if ipc is not None:
                ipc.broadcast(
                    {
                        "type": "done",
                        "status": "info",
                        "title": title,
                        "subtitle": subtitle,
                        "body": "",
                        "can_undo": False,
                    }
                )
            return res
        else:
            if ipc is not None:
                ipc.broadcast(
                    {
                        "type": "done",
                        "status": "info",
                        "title": "PIME Brain unavailable",
                        "subtitle": "Could not record feedback right now",
                        "body": "",
                        "can_undo": False,
                    }
                )
            return None

    return None


def _process_snapshot(
    snapshot: ClipboardSnapshot,
    *,
    trigger_mode: str,
    gatekeeper: Gatekeeper,
    router: IntentRouter,
    executor: ActionExecutor,
    memory_client: MemoryClient | None = None,
    on_thinking: Callable[[str], None] | None = None,
    on_stream_preview: Callable[[str, str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
    on_pending_command: Callable[[PendingCommandSession], None] | None = None,
    pause_on_sensitive: bool = False,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    verdict = gatekeeper.evaluate(
        snapshot,
        allow_duplicate=(trigger_mode in {"double_copy", "simulate"}),
    )
    if not verdict.allowed:
        return {
            "source_app": snapshot.frontmost_app,
            "gate": {"allowed": False, "reason": verdict.reason},
            "backend": router.backend_name,
            "decision": None,
            "action": None,
        }

    if on_thinking is not None:
        on_thinking("Reading screenshot…" if snapshot.has_image else "Thinking…")

    enriched = EnrichedEvent(snapshot=snapshot, trigger_mode=trigger_mode)
    decision, action = execute_agentic_route(
        enriched,
        router=router,
        executor=executor,
        source_app=snapshot.frontmost_app,
        memory_client=memory_client,
        on_thinking=on_thinking,
        on_stream_preview=on_stream_preview,
        pause_on_sensitive=pause_on_sensitive,
        on_pending_command=on_pending_command,
        cancel_event=cancel_event,
    )
    if on_result is not None:
        on_result(decision, action)
    return {
        "source_app": snapshot.frontmost_app,
        "gate": {"allowed": True, "reason": verdict.reason},
        "backend": router.backend_name,
        "decision": decision.to_dict(),
        "action": {
            "executed": action.executed,
            "status": action.status,
            "requires_approval": action.requires_approval,
            "detail": action.detail,
        },
    }


def _print_pipeline_summary(result: dict[str, Any], *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(result, indent=2))
        return

    gate = result["gate"]
    if not gate["allowed"]:
        print(f"[Gatekeeper BLOCKED] reason={gate['reason']} (app={result['source_app']})")
        return

    dec = result["decision"]
    act = result["action"]
    print(
        f"[{result['backend']}] intent={dec['intent']} "
        f"(confidence={dec['confidence']:.2f}, app={result['source_app']})"
    )
    if dec.get("reasoning"):
        print(f"  why: {dec['reasoning']}")
    if dec.get("title"):
        print(f"  item: {dec['title']}")
    print(f"  -> {act['status']}: {act['detail']}")


def _pid_is_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _claim_watcher_pid_file(state_dir: Path) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    pid_file = state_dir / "watcher.pid"
    my_pid = os.getpid()
    if pid_file.is_file():
        try:
            old_pid = int(pid_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            old_pid = 0
        if old_pid > 1 and old_pid != my_pid and _pid_is_alive(old_pid):
            try:
                os.kill(old_pid, signal.SIGTERM)
                for _ in range(8):
                    if not _pid_is_alive(old_pid):
                        break
                    time.sleep(0.02)
            except OSError:
                pass
    try:
        pid_file.write_text(f"{my_pid}\n", encoding="utf-8")
    except OSError:
        pass
    return pid_file


def _notify_running_watcher_settings_changed(state_dir: Path) -> None:
    sock_path = state_dir.expanduser() / "companion.sock"
    if not sock_path.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.35)
            sock.connect(str(sock_path))
            sock.sendall(b'{"type":"reload_settings"}\n')
    except OSError:
        pass


def _settings_mtime(state_dir: Path) -> float:
    try:
        return settings_file_path(state_dir).stat().st_mtime
    except OSError:
        return 0.0


def _poll_clipboard_safely(
    tracker: Any,
    *,
    on_demand: bool,
    last_warn_mono: float = 0.0,
    now_mono: float | None = None,
    warn_cooldown_sec: float = 10.0,
) -> tuple[tuple[ClipboardSnapshot, str] | None, float]:
    """Poll clipboard safely so transient clipprobe/OS timeouts never crash the daemon."""
    if on_demand:
        return (None, last_warn_mono)
    try:
        return (tracker.poll(), last_warn_mono)
    except Exception as exc:
        ts = time.monotonic() if now_mono is None else now_mono
        if last_warn_mono <= 0.0 or (ts - last_warn_mono >= warn_cooldown_sec):
            print(f"[Tori Warning] Clipboard poll failed cleanly (continuing): {exc}")
            return (None, ts)
        return (None, last_warn_mono)


async def _watch_loop(args: argparse.Namespace) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)

    state_dir = Path(args.state_dir).expanduser()
    migrate_legacy_state_dir_if_needed(state_dir)
    load_dotenv_file(state_dir / ".env")
    pid_file = _claim_watcher_pid_file(state_dir)
    my_pid_str = str(os.getpid())
    parent_pid = getattr(args, "parent_pid", None)
    last_liveness_check = time.monotonic()

    rt = _resolve_runtime_settings(state_dir, args.calendar_target)
    last_seen_settings_mtime = _settings_mtime(state_dir)
    cmd_queue: queue.Queue[dict[str, Any]] = queue.Queue()
    ipc: CompanionIPCServer | None = None

    def _effective_router_params(runtime_cfg: dict[str, Any]) -> tuple[str, str | None, str]:
        eff_backend = (
            args.backend
            if args.backend and args.backend != "auto"
            else (runtime_cfg.get("preferred_backend") or "auto")
        )
        pref_model = str(runtime_cfg.get("preferred_model") or "").strip()
        eff_model = args.model or pref_model or None
        eff_ollama = pref_model if (eff_backend == "ollama" and pref_model) else args.ollama_model
        return eff_backend, eff_model, eff_ollama

    def _build_active_router(runtime_cfg: dict[str, Any]) -> IntentRouter:
        eff_b, eff_m, eff_o = _effective_router_params(runtime_cfg)
        return IntentRouter(backend=select_backend(eff_b, model=eff_m, ollama_model=eff_o))

    def _active_model_display(runtime_cfg: dict[str, Any], active_router: IntentRouter) -> str:
        _, eff_m, eff_o = _effective_router_params(runtime_cfg)
        if active_router.backend_name == "ollama":
            return eff_o
        return eff_m or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL

    router = _build_active_router(rt)
    active_cancel_event = threading.Event()
    autofill_store = AutofillStore(db_path=state_dir / "memory.db")
    try:
        autofill_store.sync_from_memories()
    except Exception:
        pass
    autofill_dispatcher: AutofillIPCDispatcher | None = None

    def _on_ipc_command(msg: dict[str, Any]) -> None:
        if autofill_dispatcher is not None and autofill_dispatcher.handle_message(msg):
            return
        if str(msg.get("type") or "") == "cancel_request":
            active_cancel_event.set()
        cmd_queue.put(msg)

    if getattr(args, "companion_sock", None):
        ipc = CompanionIPCServer(
            Path(args.companion_sock).expanduser(),
            on_command=_on_ipc_command,
        )
        ipc.start()

    probe = MacOSPasteboardProbe()
    tracker = ClipboardTracker(probe=probe, double_copy=args.double_copy, image_single_copy=True)
    gatekeeper = Gatekeeper(custom_ignored_apps=rt["ignored_apps"])
    ask_first = bool(getattr(args, "ask_first", False))
    on_demand = bool(getattr(args, "on_demand", False))
    pending_cmd_session: PendingCommandSession | None = None
    session_memory = ConversationMemory(max_turns=5)
    memory_client: MemoryClient | None = None
    try:
        memory_client = MemoryClient(local_db_path=state_dir / "memory.db")
    except Exception as exc:
        print(f"[Tori Warning] Failed to initialize MemoryClient: {exc}")
    active_watch_ids: set[str] = set()
    last_watch_poll = 0.0
    last_poll_warn_mono = 0.0
    executor = ActionExecutor(
        state_dir=state_dir,
        on_self_write=gatekeeper.mark_self_write,
        calendar_target=rt["calendar_target"],
        macos_integrations=not args.no_macos,
        suppress_os_notifications=(ipc is not None),
        dry_run=args.dry_run,
    )

    def _broadcast_status(*, paused: bool, muted_apps: list[str], runtime_cfg: dict[str, Any] | None = None) -> None:
        if ipc is not None:
            cfg_now = runtime_cfg or _resolve_runtime_settings(state_dir, args.calendar_target)
            ipc.broadcast(
                {
                    "type": "status",
                    "paused": bool(paused),
                    "muted_apps": list(muted_apps),
                    "autofill_enabled": bool(cfg_now.get("autofill_enabled", True)),
                    "autofill_learn_prompts": bool(cfg_now.get("autofill_learn_prompts", True)),
                    "autofill_muted_apps": list(cfg_now.get("autofill_muted_apps", [])),
                    "autostart": is_autostart_enabled(),
                    "backend": router.backend_name,
                    "preferred_backend": str(cfg_now.get("preferred_backend") or "auto"),
                    "preferred_model": str(cfg_now.get("preferred_model") or ""),
                    "model": _active_model_display(cfg_now, router),
                    "api_key_hint": mask_api_key(os.environ.get("GEMINI_API_KEY", "")),
                }
            )

    def _on_autofill_status_change(updated_cfg: dict[str, Any]) -> None:
        nonlocal last_seen_settings_mtime
        last_seen_settings_mtime = _settings_mtime(state_dir)
        _broadcast_status(
            paused=bool(updated_cfg.get("paused", False)),
            muted_apps=list(updated_cfg.get("ignored_apps", [])),
            runtime_cfg=updated_cfg,
        )

    autofill_dispatcher = AutofillIPCDispatcher(
        store=autofill_store,
        state_dir=state_dir,
        ipc=ipc,
        get_router=lambda: router,
        get_memory_store=lambda: memory_client,
        on_status_change=_on_autofill_status_change,
        on_suppress_clipboard=gatekeeper.suppress_for,
    )

    _broadcast_status(paused=bool(rt["paused"]), muted_apps=list(rt["ignored_apps"]), runtime_cfg=rt)

    def _emit_thinking(subtitle: str) -> None:
        if active_cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        if ipc is not None:
            ipc.broadcast({"type": "thinking", "subtitle": subtitle})

    def _emit_stream(title: str, partial_body: str) -> None:
        if active_cancel_event.is_set():
            raise RequestCancelledError("Stopped by user")
        if ipc is not None and partial_body:
            ipc.broadcast(
                {
                    "type": "stream_chunk",
                    "title": (title or "Tori")[:72],
                    "body": partial_body[:12000],
                }
            )

    def _emit_result(decision: RouteDecision, action: ActionResult) -> None:
        if active_cancel_event.is_set():
            return
        if ipc is not None:
            ipc.broadcast(format_done_event(decision, action))

    def _store_pending(sess: PendingCommandSession) -> None:
        nonlocal pending_cmd_session
        pending_cmd_session = sess

    def _record_session_turn(instruction_text: str, res_payload: dict[str, Any], *, is_refine: bool) -> None:
        dec_dict = res_payload.get("decision") or {}
        act_dict = res_payload.get("action") or {}
        if act_dict.get("requires_approval"):
            return
        reply_text = str(dec_dict.get("body") or dec_dict.get("summary") or act_dict.get("detail") or "").strip()
        if not reply_text:
            return
        if is_refine:
            session_memory.append(instruction_text, reply_text)
        else:
            session_memory.start_fresh(instruction_text, reply_text)

    try:
        if on_demand:
            mode_desc = "silent on-demand mode"
        elif ask_first:
            mode_desc = "ask-first on copy & screenshots"
        else:
            mode_desc = "double Cmd+C + screenshots" if args.double_copy else "every Cmd+C + screenshots"
        print(
            f"Tori watching macOS clipboard ({mode_desc}, backend={router.backend_name}, "
            f"model={_active_model_display(rt, router)}, "
            f"calendar={rt['calendar_target']}, dry_run={args.dry_run}). Press Ctrl+C to stop."
        )

        while True:
            now_mono = time.monotonic()
            if now_mono - last_liveness_check >= 1.5:
                last_liveness_check = now_mono
                if parent_pid is not None and not _pid_is_alive(int(parent_pid)):
                    break
                try:
                    owner = pid_file.read_text(encoding="utf-8").strip()
                    if owner and owner != my_pid_str:
                        break
                except OSError:
                    pass
                cur_mtime = _settings_mtime(state_dir)
                if cur_mtime != last_seen_settings_mtime:
                    last_seen_settings_mtime = cur_mtime
                    load_dotenv_file(state_dir / ".env")
                    synced = _resolve_runtime_settings(state_dir, args.calendar_target)
                    gatekeeper.set_custom_ignored_apps(synced["ignored_apps"])
                    executor.set_targets(calendar_target=synced["calendar_target"])
                    router = _build_active_router(synced)
                    _broadcast_status(
                        paused=bool(synced["paused"]),
                        muted_apps=list(synced["ignored_apps"]),
                        runtime_cfg=synced,
                    )

            while not cmd_queue.empty():
                try:
                    cmd = cmd_queue.get_nowait()
                except queue.Empty:
                    break
                cmd_type = str(cmd.get("type") or "")
                if cmd_type == "reload_settings":
                    last_seen_settings_mtime = _settings_mtime(state_dir)
                    load_dotenv_file(state_dir / ".env")
                    synced = _resolve_runtime_settings(state_dir, args.calendar_target)
                    gatekeeper.set_custom_ignored_apps(synced["ignored_apps"])
                    executor.set_targets(calendar_target=synced["calendar_target"])
                    router = _build_active_router(synced)
                    _broadcast_status(
                        paused=bool(synced["paused"]),
                        muted_apps=list(synced["ignored_apps"]),
                        runtime_cfg=synced,
                    )
                elif cmd_type == "update_ai_config":
                    new_backend = str(cmd.get("backend") or "auto").strip().lower()
                    new_model = str(cmd.get("model") or "").strip()
                    raw_key = str(cmd.get("api_key") or "").strip()
                    clear_key = bool(cmd.get("clear_api_key"))
                    if clear_key:
                        upsert_dotenv_vars(state_dir / ".env", {"GEMINI_API_KEY": None}, environ=os.environ)
                    elif raw_key:
                        upsert_dotenv_vars(state_dir / ".env", {"GEMINI_API_KEY": raw_key}, environ=os.environ)
                    save_user_settings(
                        state_dir,
                        preferred_backend=new_backend,
                        preferred_model=new_model,
                    )
                    last_seen_settings_mtime = _settings_mtime(state_dir)
                    synced = _resolve_runtime_settings(state_dir, args.calendar_target)
                    router = _build_active_router(synced)
                    _broadcast_status(
                        paused=bool(synced["paused"]),
                        muted_apps=list(synced["ignored_apps"]),
                        runtime_cfg=synced,
                    )
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "done",
                                "status": "info",
                                "title": "AI Model Updated",
                                "subtitle": f"Active: {router.backend_name} · {_active_model_display(synced, router)}"[:72],
                                "body": "",
                                "can_undo": False,
                            }
                        )
                elif cmd_type == "toggle_pause":
                    cur = load_user_settings(state_dir)
                    updated = save_user_settings(state_dir, paused=not bool(cur["paused"]))
                    last_seen_settings_mtime = _settings_mtime(state_dir)
                    _broadcast_status(paused=bool(updated["paused"]), muted_apps=list(updated.get("ignored_apps", [])))
                elif cmd_type == "toggle_autostart":
                    cur = load_user_settings(state_dir)
                    if is_autostart_enabled():
                        disable_autostart(run_launchctl=False)
                        done_title = "Launch at Login disabled"
                        done_sub = "Tori will stay off until you open it"
                    else:
                        enable_autostart(default_installed_or_local_app(), run_launchctl=False)
                        done_title = "Launch at Login enabled"
                        done_sub = "Tori will start automatically when you log in"
                    _broadcast_status(paused=bool(cur["paused"]), muted_apps=list(cur.get("ignored_apps", [])))
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "done",
                                "status": "info",
                                "title": done_title,
                                "subtitle": done_sub,
                                "body": "",
                                "can_undo": False,
                            }
                        )
                elif cmd_type == "mute_app":
                    app_to_mute = str(cmd.get("app") or "").strip()
                    if app_to_mute:
                        updated = save_user_settings(state_dir, ignore_app=app_to_mute)
                        gatekeeper.set_custom_ignored_apps(updated.get("ignored_apps", []))
                        _broadcast_status(
                            paused=bool(updated["paused"]),
                            muted_apps=list(updated.get("ignored_apps", [])),
                        )
                        if ipc is not None:
                            ipc.broadcast(
                                {
                                    "type": "done",
                                    "status": "info",
                                    "title": f"Muted in {app_to_mute}"[:48],
                                    "subtitle": "Right-click Owl anytime to unmute",
                                    "body": "",
                                    "can_undo": False,
                                }
                            )
                elif cmd_type == "unmute_apps":
                    single_app = str(cmd.get("app") or "").strip()
                    if single_app:
                        updated = save_user_settings(state_dir, unignore_app=single_app)
                        done_title = f"Unmuted {single_app}"[:48]
                    else:
                        updated = save_user_settings(state_dir, clear_ignored_apps=True)
                        done_title = "Unmuted all apps"
                    gatekeeper.set_custom_ignored_apps(updated.get("ignored_apps", []))
                    _broadcast_status(
                        paused=bool(updated["paused"]),
                        muted_apps=list(updated.get("ignored_apps", [])),
                    )
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "done",
                                "status": "info",
                                "title": done_title,
                                "subtitle": "Tori active again",
                                "body": "",
                                "can_undo": False,
                            }
                        )
                elif cmd_type == "undo":
                    undo_res = await asyncio.to_thread(executor.undo_last_action)
                    if ipc is not None:
                        ipc.broadcast(format_done_event(None, undo_res))
                elif cmd_type == "clear_session":
                    session_memory.clear()
                elif cmd_type == "cancel_request":
                    active_cancel_event.set()
                    pending_cmd_session = None
                    if ipc is not None:
                        ipc.broadcast({"type": "cancelled"})
                elif cmd_type == "confirm_command_response":
                    approved = bool(cmd.get("approved"))
                    sess = pending_cmd_session
                    pending_cmd_session = None
                    if sess is None:
                        continue
                    if not approved:
                        if ipc is not None:
                            ipc.broadcast(
                                {
                                    "type": "done",
                                    "status": "info",
                                    "title": "Command cancelled",
                                    "subtitle": "No shell changes were made",
                                    "body": "",
                                    "can_undo": False,
                                }
                            )
                        continue
                    dyn = _resolve_runtime_settings(state_dir, args.calendar_target)
                    executor.set_targets(calendar_target=dyn["calendar_target"])
                    active_cancel_event = threading.Event()
                    eff_memory_client = _effective_memory_client(memory_client, paused=bool(dyn["paused"]))
                    try:
                        res = await asyncio.to_thread(
                            resume_pending_command,
                            sess,
                            router=router,
                            executor=executor,
                            memory_client=eff_memory_client,
                            on_thinking=_emit_thinking,
                            on_stream_preview=_emit_stream,
                            on_result=_emit_result,
                            on_pending_command=_store_pending,
                            cancel_event=active_cancel_event,
                        )
                        if sess.user_instruction:
                            _record_session_turn(
                                sess.user_instruction,
                                res,
                                is_refine=sess.is_refinement,
                            )
                        _print_pipeline_summary(res, as_json=args.json)
                    except RequestCancelledError:
                        if ipc is not None:
                            ipc.broadcast({"type": "cancelled"})
                    except Exception as exc:
                        print(f"[Tori Warning] Approved command failed: {exc}")
                        if ipc is not None:
                            ipc.broadcast(
                                {
                                    "type": "done",
                                    "status": "error",
                                    "title": "Action failed",
                                    "subtitle": str(exc)[:68],
                                    "body": "",
                                    "can_undo": False,
                                }
                            )
                elif cmd_type in {"nudge_action", "prompt_submit", "refine_submit"}:
                    instruction = str(cmd.get("instruction") or "").strip()
                    include_screen = bool(cmd.get("include_screen"))
                    explicit_image_path = str(cmd.get("image_path") or "").strip()
                    raw_cursor_ctx = cmd.get("cursor_context")
                    cursor_ctx = raw_cursor_ctx if isinstance(raw_cursor_ctx, dict) else None
                    source_app_override = str(cmd.get("source_app") or "")
                    previous_output = str(cmd.get("previous_output") or "")
                    is_voice = bool(cmd.get("is_voice"))
                    is_refine = cmd_type == "refine_submit"
                    if not (instruction or include_screen or previous_output or explicit_image_path):
                        continue
                    pending_cmd_session = None
                    conv_ctx = session_memory.format_context() if is_refine else ""
                    dyn = _resolve_runtime_settings(state_dir, args.calendar_target)
                    executor.set_targets(calendar_target=dyn["calendar_target"])
                    active_cancel_event = threading.Event()
                    eff_memory_client = _effective_memory_client(memory_client, paused=bool(dyn["paused"]))
                    try:
                        res = await asyncio.to_thread(
                            run_inline_prompt,
                            instruction,
                            probe=probe,
                            gatekeeper=gatekeeper,
                            router=router,
                            executor=executor,
                            memory_client=eff_memory_client,
                            on_thinking=_emit_thinking,
                            on_stream_preview=_emit_stream,
                            on_result=_emit_result,
                            on_pending_command=_store_pending,
                            pause_on_sensitive=(ipc is not None),
                            include_screen=include_screen,
                            explicit_image_path=explicit_image_path,
                            cursor_context=cursor_ctx,
                            source_app_override=source_app_override,
                            previous_output=previous_output,
                            conversation_history=conv_ctx,
                            is_voice=is_voice,
                            state_dir=state_dir,
                            cancel_event=active_cancel_event,
                        )
                        _record_session_turn(
                            instruction or "Explain screen region",
                            res,
                            is_refine=is_refine,
                        )
                        _print_pipeline_summary(res, as_json=args.json)
                    except RequestCancelledError:
                        if ipc is not None:
                            ipc.broadcast({"type": "cancelled"})
                    except Exception as exc:
                        print(f"[Tori Warning] Prompt failed: {exc}")
                        if ipc is not None:
                            ipc.broadcast(
                                {
                                    "type": "done",
                                    "status": "error",
                                    "title": "Action failed",
                                    "subtitle": str(exc)[:68],
                                    "body": "",
                                    "can_undo": False,
                                }
                            )
                elif cmd_type == "watch_alert_response":
                    await asyncio.to_thread(
                        handle_watch_alert_response_command,
                        cmd,
                        memory_client=memory_client,
                        ipc=ipc,
                        active_watch_ids=active_watch_ids,
                    )

            if ipc is not None and memory_client is not None and (now_mono - last_watch_poll >= 5.0):
                last_watch_poll = now_mono
                dyn_p = _resolve_runtime_settings(state_dir, args.calendar_target)
                if not dyn_p["paused"]:
                    await asyncio.to_thread(
                        poll_and_broadcast_watch_alerts,
                        memory_client,
                        ipc,
                        active_watch_ids=active_watch_ids,
                        paused=False,
                    )

            polled, last_poll_warn_mono = _poll_clipboard_safely(
                tracker,
                on_demand=on_demand,
                last_warn_mono=last_poll_warn_mono,
                now_mono=now_mono,
            )
            if polled is not None:
                dyn = _resolve_runtime_settings(state_dir, args.calendar_target)
                gatekeeper.set_custom_ignored_apps(dyn["ignored_apps"])
                if dyn["paused"]:
                    await asyncio.sleep(args.interval)
                    continue
                executor.set_targets(calendar_target=dyn["calendar_target"])
                snap, trig_mode = polled
                if ask_first:
                    nudge_ev = build_copy_nudge_event(snap, gatekeeper=gatekeeper)
                    if nudge_ev is not None:
                        if ipc is not None:
                            ipc.broadcast(nudge_ev)
                        if not args.json:
                            print(
                                f"[Copy -> Ask] app={nudge_ev['source_app']} | {nudge_ev['title']} "
                                f"| {nudge_ev['subtitle']}"
                            )
                else:
                    active_cancel_event = threading.Event()
                    eff_memory_client = _effective_memory_client(memory_client, paused=bool(dyn["paused"]))
                    try:
                        pending_cmd_session = None
                        res = await asyncio.to_thread(
                            _process_snapshot,
                            snap,
                            trigger_mode=trig_mode,
                            gatekeeper=gatekeeper,
                            router=router,
                            executor=executor,
                            memory_client=eff_memory_client,
                            on_thinking=_emit_thinking,
                            on_stream_preview=_emit_stream,
                            on_result=_emit_result,
                            on_pending_command=_store_pending,
                            pause_on_sensitive=(ipc is not None),
                            cancel_event=active_cancel_event,
                        )
                        _print_pipeline_summary(res, as_json=args.json)
                    except RequestCancelledError:
                        if ipc is not None:
                            ipc.broadcast({"type": "cancelled"})
                    except Exception as exc:
                        print(f"[Tori Warning] Failed to process clipboard event: {exc}")
                        if ipc is not None:
                            ipc.broadcast(
                                {
                                    "type": "done",
                                    "status": "error",
                                    "title": "Action failed",
                                    "subtitle": str(exc)[:68],
                                    "body": "",
                                    "can_undo": False,
                                }
                            )
            await asyncio.sleep(args.interval)
    finally:
        still_owner = True
        try:
            current_owner = pid_file.read_text(encoding="utf-8").strip()
            if current_owner == my_pid_str:
                pid_file.unlink(missing_ok=True)
            elif current_owner:
                still_owner = False
        except OSError:
            pass
        if ipc is not None:
            if still_owner:
                ipc.close()
            else:
                ipc._closed = True
                if ipc._server_sock is not None:
                    try:
                        ipc._server_sock.close()
                    except OSError:
                        pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tori",
        description="Tori — Lean macOS AI Companion powered by Gemini 4 Argon",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    doc = sub.add_parser("doctor", help="Check native Swift clipprobe and Vertex Argon 4 readiness")
    doc.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    doc.add_argument("--json", action="store_true")

    sim = sub.add_parser("simulate", help="Test a sample string through the router")
    sim.add_argument("text")
    sim.add_argument("--app", default="Slack")
    sim.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default="auto")
    sim.add_argument("--model", default=None)
    sim.add_argument("--ollama-model", default="gemma4:26b")
    sim.add_argument("--calendar-target", choices=["auto", "apple-calendar", "gcal", "both"], default="auto")
    sim.add_argument("--execute", action="store_true")
    sim.add_argument("--no-macos", action="store_true")
    sim.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    sim.add_argument("--json", action="store_true")

    sim_img = sub.add_parser("simulate-image", help="Test a screenshot/image through multimodal routing")
    sim_img.add_argument("image_path")
    sim_img.add_argument("--app", default="Preview")
    sim_img.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default="auto")
    sim_img.add_argument("--model", default=None)
    sim_img.add_argument("--ollama-model", default="gemma4:26b")
    sim_img.add_argument("--calendar-target", choices=["auto", "apple-calendar", "gcal", "both"], default="auto")
    sim_img.add_argument("--execute", action="store_true")
    sim_img.add_argument("--no-macos", action="store_true")
    sim_img.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    sim_img.add_argument("--json", action="store_true")

    once = sub.add_parser("once", help="Read the live macOS clipboard once and run")
    once.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default="auto")
    once.add_argument("--model", default=None)
    once.add_argument("--ollama-model", default="gemma4:26b")
    once.add_argument("--calendar-target", choices=["auto", "apple-calendar", "gcal", "both"], default="auto")
    once.add_argument("--dry-run", action="store_true")
    once.add_argument("--no-macos", action="store_true")
    once.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    once.add_argument("--json", action="store_true")

    watch = sub.add_parser("watch", help="Watch macOS clipboard and gently ask on copies & screenshots")
    watch.add_argument("--double-copy", action="store_true")
    watch.add_argument("--ask-first", action="store_true")
    watch.add_argument("--on-demand", action="store_true")
    watch.add_argument("--backend", choices=["auto", "vertex", "ollama", "gemini", "rules"], default="auto")
    watch.add_argument("--model", default=None)
    watch.add_argument("--ollama-model", default="gemma4:26b")
    watch.add_argument("--calendar-target", choices=["auto", "apple-calendar", "gcal", "both"], default="auto")
    watch.add_argument("--dry-run", action="store_true")
    watch.add_argument("--no-macos", action="store_true")
    watch.add_argument("--interval", type=float, default=0.08)
    watch.add_argument("--companion-sock", default=None)
    watch.add_argument("--parent-pid", type=int, default=None)
    watch.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    watch.add_argument("--json", action="store_true")

    hist = sub.add_parser("history", help="Show recent Tori audit log entries")
    hist.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    hist.add_argument("--limit", type=int, default=10)

    undo = sub.add_parser("undo", help="Undo the most recent Tori action")
    undo.add_argument("--no-macos", action="store_true")
    undo.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)

    settings = sub.add_parser("settings", help="Configure AI model/key, calendar target, muted apps, and pause state")
    settings.add_argument("--calendar-target", choices=["apple-calendar", "gcal", "both"], default=None)
    settings.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default=None)
    settings.add_argument("--model", default=None)
    settings.add_argument("--api-key", default=None)
    settings.add_argument("--clear-api-key", action="store_true")
    settings.add_argument("--ignore-app", default=None)
    settings.add_argument("--unignore-app", default=None)
    settings.add_argument("--clear-ignored-apps", action="store_true")
    pause_grp = settings.add_mutually_exclusive_group()
    pause_grp.add_argument("--pause", action="store_true")
    pause_grp.add_argument("--resume", action="store_true")
    settings.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)

    build_app = sub.add_parser("build-app", help="Package Tori.app floating companion bundle")
    build_app.add_argument("--output", default=None)

    pkg_dmg = sub.add_parser("package-dmg", help="Build standalone Tori.app and package a drag-to-Applications .dmg")
    pkg_dmg.add_argument("--output", default=None)
    pkg_dmg.add_argument("--json", action="store_true")

    install = sub.add_parser("install", help="Build and install Tori.app into /Applications with Launch at Login")
    install.add_argument("--dest-dir", default="/Applications")
    install.add_argument("--no-login-item", action="store_true")
    install.add_argument("--json", action="store_true")

    uninstall = sub.add_parser("uninstall", help="Remove installed Tori.app and disable Launch at Login")
    uninstall.add_argument("--dest-dir", default="/Applications")
    uninstall.add_argument("--json", action="store_true")

    af = sub.add_parser("autofill", help="Manage Tori local universal autofill profile entries")
    af_sub = af.add_subparsers(dest="autofill_cmd", required=True)

    af_list = af_sub.add_parser("list", help="List saved autofill entries")
    af_list.add_argument("--profile", default=None)
    af_list.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    af_list.add_argument("--json", action="store_true")

    af_add = af_sub.add_parser("add", help="Add or update an autofill entry")
    af_add.add_argument("key", help="Field key (e.g. email, phone, full_name, github_url)")
    af_add.add_argument("value", help="Value to fill")
    af_add.add_argument("--label", default="")
    af_add.add_argument("--aliases", default="", help="Comma-separated extra field labels")
    af_add.add_argument("--profile", default="personal")
    af_add.add_argument("--domains", default="", help="Comma-separated host or app hints")
    af_add.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)
    af_add.add_argument("--json", action="store_true")

    af_rm = af_sub.add_parser("remove", help="Remove autofill entry by numeric ID or field key")
    af_rm.add_argument("target", help="Numeric entry ID or field key")
    af_rm.add_argument("--profile", default=None)
    af_rm.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_project_env()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        state_dir = Path(args.state_dir).expanduser()
        report = collect_doctor_report(state_dir)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print("Tori Doctor")
            print("----------------")
            print(f"Native Swift clipprobe : {'OK' if report['native_clipprobe'] else 'MISSING'} ({report['native_clipprobe_path']})")
            print(f"Default LLM Model      : {report['default_model']}")
            print(f"Vertex AI (Argon 4)    : {'READY' if report['vertex_ready'] else 'UNCONFIGURED'} (project={report['vertex_project']}, adc={report['vertex_adc_present']})")
            print(f"Calendar Target        : {report['calendar_target']} (paused={report['paused']})")
            print(f"Muted Apps             : {', '.join(report['ignored_apps']) or 'none'}")
            print(f"Installed App          : {'YES' if report['installed_app'] else 'NO'} (/Applications/Tori.app)")
            print(f"Launch at Login        : {'ENABLED' if report['autostart'] else 'DISABLED'}")
            if report.get("pime_brain_reachable"):
                pime_line = (
                    f"READY (events={report.get('pime_events_count', 0)}, "
                    f"memories={report.get('pime_memories_count', 0)})"
                )
            else:
                pime_line = f"UNREACHABLE ({report.get('pime_brain_url')})"
            print(f"PIME Brain             : {pime_line}")
        return 0

    if args.command in {"simulate", "simulate-image"}:
        state_dir = Path(args.state_dir).expanduser()
        rt = _resolve_runtime_settings(state_dir, args.calendar_target)
        if args.command == "simulate":
            snap = ClipboardSnapshot(
                change_count=1,
                text=args.text,
                types=("public.utf8-plain-text",),
                frontmost_app=args.app,
                timestamp=time.time(),
            )
            trig = "simulate"
        else:
            img_path = Path(args.image_path).expanduser().resolve()
            if not img_path.is_file():
                raise SystemExit(f"Image file not found: {img_path}")
            mime = "image/jpeg" if img_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            snap = ClipboardSnapshot(
                change_count=1,
                text="",
                types=("public.png",),
                frontmost_app=args.app,
                timestamp=time.time(),
                image_path=str(img_path),
                image_mime_type=mime,
            )
            trig = "image_copy"

        gatekeeper = Gatekeeper(custom_ignored_apps=rt["ignored_apps"])
        router = IntentRouter(
            backend=select_backend(args.backend, model=args.model, ollama_model=args.ollama_model)
        )
        executor = ActionExecutor(
            state_dir=state_dir,
            on_self_write=gatekeeper.mark_self_write,
            calendar_target=rt["calendar_target"],
            macos_integrations=not args.no_macos,
            dry_run=not args.execute,
        )
        res = _process_snapshot(
            snap,
            trigger_mode=trig,
            gatekeeper=gatekeeper,
            router=router,
            executor=executor,
        )
        _print_pipeline_summary(res, as_json=args.json)
        return 0

    if args.command == "once":
        state_dir = Path(args.state_dir).expanduser()
        rt = _resolve_runtime_settings(state_dir, args.calendar_target)
        probe = MacOSPasteboardProbe()
        snap = probe.read()
        gatekeeper = Gatekeeper(custom_ignored_apps=rt["ignored_apps"])
        router = IntentRouter(
            backend=select_backend(args.backend, model=args.model, ollama_model=args.ollama_model)
        )
        executor = ActionExecutor(
            state_dir=state_dir,
            on_self_write=gatekeeper.mark_self_write,
            calendar_target=rt["calendar_target"],
            macos_integrations=not args.no_macos,
            dry_run=args.dry_run,
        )
        res = _process_snapshot(
            snap,
            trigger_mode="once",
            gatekeeper=gatekeeper,
            router=router,
            executor=executor,
        )
        _print_pipeline_summary(res, as_json=args.json)
        return 0

    if args.command == "history":
        audit_file = Path(args.state_dir).expanduser() / "audit.jsonl"
        if not audit_file.is_file():
            print("No Tori actions recorded yet.")
            return 0
        lines = audit_file.read_text(encoding="utf-8").splitlines()[-args.limit :]
        for line in lines:
            rec = json.loads(line)
            print(f"{rec['timestamp']} | app={rec['source_app']} | intent={rec['intent']} | status={rec['status']}")
        return 0

    if args.command == "undo":
        state_dir = Path(args.state_dir).expanduser()
        executor = ActionExecutor(state_dir=state_dir, macos_integrations=not args.no_macos)
        res = executor.undo_last_action()
        print(res.detail)
        return 0

    if args.command == "settings":
        state_dir = Path(args.state_dir).expanduser()
        paused_val: bool | None = True if args.pause else (False if args.resume else None)
        has_mutations = any(
            [
                paused_val is not None,
                args.calendar_target is not None,
                args.backend is not None,
                args.model is not None,
                args.api_key is not None,
                bool(args.clear_api_key),
                args.ignore_app is not None,
                args.unignore_app is not None,
                bool(args.clear_ignored_apps),
            ]
        )
        if not has_mutations:
            current = dict(load_user_settings(state_dir))
            local_env: dict[str, str] = {}
            load_dotenv_file(state_dir / ".env", environ=local_env)
            hint = mask_api_key(local_env.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY", ""))
            if hint:
                current["api_key_hint"] = hint
            print(json.dumps(current, indent=2))
            return 0
        if args.clear_api_key:
            upsert_dotenv_vars(state_dir / ".env", {"GEMINI_API_KEY": None}, environ=os.environ)
        elif args.api_key is not None and args.api_key.strip():
            upsert_dotenv_vars(state_dir / ".env", {"GEMINI_API_KEY": args.api_key.strip()}, environ=os.environ)
        updated = dict(
            save_user_settings(
                state_dir,
                paused=paused_val,
                calendar_target=args.calendar_target,
                preferred_backend=args.backend,
                preferred_model=args.model,
                ignore_app=args.ignore_app,
                unignore_app=args.unignore_app,
                clear_ignored_apps=bool(args.clear_ignored_apps),
            )
        )
        local_env = {}
        load_dotenv_file(state_dir / ".env", environ=local_env)
        hint = mask_api_key(local_env.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY", ""))
        if hint:
            updated["api_key_hint"] = hint
        _notify_running_watcher_settings_changed(state_dir)
        print(json.dumps(updated, indent=2))
        return 0

    if args.command == "build-app":
        dest = Path(args.output).expanduser() if args.output else None
        built = build_companion_app_bundle(dest)
        print(f"Built {built}")
        return 0

    if args.command == "package-dmg":
        dest = Path(args.output).expanduser() if args.output else None
        dmg_file = build_companion_dmg(dest)
        if args.json:
            print(json.dumps({"dmg_path": str(dmg_file), "size_bytes": dmg_file.stat().st_size}, indent=2))
        else:
            print(f"Packaged {dmg_file}")
        return 0

    if args.command == "install":
        info = install_tori_app(
            dest_dir=Path(args.dest_dir).expanduser(),
            enable_login_item=not bool(args.no_login_item),
            run_launchctl=False,
        )
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            print(f"Installed {info['installed_app']}")
            if info["launch_at_login"]:
                print(f"Launch at Login enabled ({info['launch_agent_plist']})")
        return 0

    if args.command == "uninstall":
        info = uninstall_tori_app(dest_dir=Path(args.dest_dir).expanduser())
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            print(
                f"Removed {info['app_path']} (app_deleted={info['removed_app']}, "
                f"login_item_removed={info['removed_launch_agent']})"
            )
        return 0

    if args.command == "autofill":
        state_dir = Path(args.state_dir).expanduser()
        store = AutofillStore(db_path=state_dir / "memory.db")
        if args.autofill_cmd == "list":
            entries = store.list_entries(profile=args.profile)
            if args.json:
                print(json.dumps(entries, indent=2, ensure_ascii=False))
            elif not entries:
                print("No autofill entries saved yet. Add one with: tori autofill add email you@example.com")
            else:
                for entry in entries:
                    print(
                        f"[{entry['id']}] {entry['label']} ({entry['field_key']} · {entry['profile']}): {entry['value']}"
                    )
            return 0
        if args.autofill_cmd == "add":
            aliases = [a.strip() for a in str(args.aliases or "").split(",") if a.strip()]
            domains = [d.strip() for d in str(args.domains or "").split(",") if d.strip()]
            try:
                saved = store.add_or_update(
                    args.key,
                    args.value,
                    label=args.label,
                    aliases=aliases,
                    profile=args.profile,
                    domain_hints=domains,
                    source="manual",
                )
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            if args.json:
                print(json.dumps(saved, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Saved [{saved['id']}] {saved['label']} ({saved['field_key']} · {saved['profile']}): {saved['value']}"
                )
            return 0
        if args.autofill_cmd == "remove":
            target = str(args.target or "").strip()
            if target.isdigit():
                removed = 1 if store.delete_entry(int(target)) else 0
            else:
                removed = store.delete_by_key(target, profile=args.profile)
            print(f"Removed {removed} autofill entr{'y' if removed == 1 else 'ies'}.")
            return 0
        return 1

    if args.command == "watch":
        try:
            return asyncio.run(_watch_loop(args))
        except KeyboardInterrupt:
            print("\nTori stopped.")
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
