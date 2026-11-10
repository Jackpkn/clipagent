from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import queue
import shutil
import time
from typing import Any, Callable
import urllib.request

from clipagent.actions import ActionExecutor
from clipagent.appbundle import build_companion_app_bundle
from clipagent.antigravity_harness import (
    is_antigravity_sdk_installed,
    run_antigravity_daemon,
    validate_antigravity_readiness,
)
from clipagent.clipboard import ClipboardTracker, MacOSPasteboardProbe, default_probe_binary_path
import sys
from clipagent.companion_ipc import (
    CompanionIPCServer,
    format_done_event,
    load_recent_history,
    pin_history_item,
    run_clipboard_now,
    run_inline_prompt,
    unpin_history_item,
)
from clipagent.contacts import ContactResolver
from clipagent.context import ScreenpipeContextStitcher
from clipagent.env import load_project_env
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ActionResult, ClipboardSnapshot, RouteDecision
from clipagent.profile import load_profile_context, profile_file_path, save_user_profile
from clipagent.router import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_VERTEX_PROJECT,
    GeminiRouterBackend,
    IntentRouter,
    OllamaRouterBackend,
    RouterBackend,
    RuleBasedRouterBackend,
    VertexRouterBackend,
    has_vertex_adc_file,
)
from clipagent.settings import load_user_settings, save_user_settings


def _probe_http(url: str, timeout: float = 0.4) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except Exception:
        return False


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
    email_flag: str | None = None,
    calendar_flag: str | None = None,
    issue_flag: str | None = None,
    github_repo_flag: str | None = None,
    linear_team_flag: str | None = None,
    note_flag: str | None = None,
    obsidian_vault_flag: str | None = None,
) -> dict[str, Any]:
    cfg = load_user_settings(state_dir)
    email_t = (
        email_flag
        if email_flag and email_flag != "auto"
        else (os.environ.get("CLIPAGENT_EMAIL_TARGET") or cfg["email_target"])
    )
    cal_t = (
        calendar_flag
        if calendar_flag and calendar_flag != "auto"
        else (os.environ.get("CLIPAGENT_CALENDAR_TARGET") or cfg["calendar_target"])
    )
    issue_t = (
        issue_flag
        if issue_flag and issue_flag != "auto"
        else (os.environ.get("CLIPAGENT_ISSUE_TARGET") or cfg["issue_target"])
    )
    note_t = (
        note_flag
        if note_flag and note_flag != "auto"
        else (os.environ.get("CLIPAGENT_NOTE_TARGET") or cfg.get("note_target", "markdown"))
    )
    gh_repo = (
        github_repo_flag
        if github_repo_flag is not None
        else (os.environ.get("CLIPAGENT_GITHUB_REPO") or cfg["github_repo"])
    )
    lin_team = (
        linear_team_flag
        if linear_team_flag is not None
        else (os.environ.get("CLIPAGENT_LINEAR_TEAM") or cfg["linear_team"])
    )
    obs_vault = (
        obsidian_vault_flag
        if obsidian_vault_flag is not None
        else (os.environ.get("CLIPAGENT_OBSIDIAN_VAULT") or cfg.get("obsidian_vault", ""))
    )
    return {
        "email_target": email_t,
        "calendar_target": cal_t,
        "issue_target": issue_t,
        "note_target": note_t,
        "github_repo": gh_repo,
        "linear_team": lin_team,
        "obsidian_vault": obs_vault,
        "paused": bool(cfg["paused"]),
    }


def collect_doctor_report(state_dir: Path | None = None) -> dict[str, Any]:
    root = state_dir or (Path.home() / ".clipagent")
    probe_bin = default_probe_binary_path()
    api_key = os.environ.get("GEMINI_API_KEY", "")
    vertex_adc = has_vertex_adc_file()
    vertex_ready = bool(vertex_adc or api_key.startswith("AQ."))
    active_model = os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    ag_ok, ag_msg = validate_antigravity_readiness(mode="vertex" if vertex_ready else "gemini")
    rt = _resolve_runtime_settings(root)
    aliases = ContactResolver(state_dir=root, macos_contacts=False).list_aliases()
    return {
        "native_clipprobe": probe_bin.is_file(),
        "native_clipprobe_path": str(probe_bin),
        "default_model": active_model,
        "vertex_ready": vertex_ready,
        "vertex_adc_present": vertex_adc,
        "vertex_project": os.environ.get("GOOGLE_CLOUD_PROJECT") or DEFAULT_VERTEX_PROJECT,
        "gemini_api_key_set": bool(api_key),
        "email_target": rt["email_target"],
        "calendar_target": rt["calendar_target"],
        "issue_target": rt["issue_target"],
        "note_target": rt["note_target"],
        "obsidian_vault": rt["obsidian_vault"],
        "paused": rt["paused"],
        "profile_configured": profile_file_path(root).is_file(),
        "contacts_aliases_count": len(aliases),
        "antigravity_sdk": is_antigravity_sdk_installed(),
        "antigravity_status": ag_msg,
        "ollama_binary": shutil.which("ollama") or ("/opt/homebrew/bin/ollama" if Path("/opt/homebrew/bin/ollama").is_file() else None),
        "ollama_server_reachable": _probe_http("http://127.0.0.1:11434/api/tags"),
        "screenpipe_server_reachable": _probe_http("http://127.0.0.1:3030/health"),
        "osascript_available": Path("/usr/bin/osascript").is_file(),
        "ready_for_zero_setup": True,
        "ag_ready": ag_ok,
    }


def _process_snapshot(
    snapshot: ClipboardSnapshot,
    *,
    trigger_mode: str,
    gatekeeper: Gatekeeper,
    stitcher: ScreenpipeContextStitcher,
    router: IntentRouter,
    executor: ActionExecutor,
    on_thinking: Callable[[str], None] | None = None,
    on_result: Callable[[RouteDecision, ActionResult], None] | None = None,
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

    enriched = stitcher.enrich(snapshot, trigger_mode=trigger_mode)
    decision = router.route(enriched)
    action = executor.execute(decision, source_app=snapshot.frontmost_app)
    if on_result is not None:
        on_result(decision, action)
    return {
        "source_app": snapshot.frontmost_app,
        "screen_context_attached": bool(enriched.screen_context),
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
    if dec.get("recipient"):
        print(f"  to:  {dec['recipient']} | subject: {dec.get('subject', '')}")
    elif dec.get("title"):
        print(f"  item: {dec['title']}")
    print(f"  -> {act['status']}: {act['detail']}")


async def _watch_loop(args: argparse.Namespace) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(line_buffering=True)
    state_dir = Path(args.state_dir).expanduser()
    rt = _resolve_runtime_settings(
        state_dir,
        args.email_target,
        args.calendar_target,
        args.issue_target,
        args.github_repo,
        args.linear_team,
        getattr(args, "note_target", None),
        getattr(args, "obsidian_vault", None),
    )
    cmd_queue: queue.Queue[dict[str, Any]] = queue.Queue()
    ipc: CompanionIPCServer | None = None
    if getattr(args, "companion_sock", None):
        ipc = CompanionIPCServer(
            Path(args.companion_sock).expanduser(),
            on_command=cmd_queue.put,
        )
        ipc.start()
        ipc.broadcast({"type": "status", "paused": rt["paused"]})
        ipc.broadcast({"type": "history_list", "items": load_recent_history(state_dir, limit=12)})

    probe = MacOSPasteboardProbe()
    tracker = ClipboardTracker(probe=probe, double_copy=args.double_copy, image_single_copy=True)
    gatekeeper = Gatekeeper()
    stitcher = ScreenpipeContextStitcher(state_dir=state_dir)
    executor = ActionExecutor(
        state_dir=state_dir,
        approval_prompt=ipc.request_approval if ipc is not None else None,
        on_self_write=gatekeeper.mark_self_write,
        email_target=rt["email_target"],
        calendar_target=rt["calendar_target"],
        issue_target=rt["issue_target"],
        note_target=rt["note_target"],
        github_repo=rt["github_repo"],
        linear_team=rt["linear_team"],
        obsidian_vault=rt["obsidian_vault"],
        macos_integrations=not args.no_macos,
        dry_run=args.dry_run,
    )

    def _emit_thinking(subtitle: str) -> None:
        if ipc is not None:
            ipc.broadcast({"type": "thinking", "subtitle": subtitle})

    def _emit_result(decision: RouteDecision, action: ActionResult) -> None:
        if ipc is not None:
            ipc.broadcast(format_done_event(decision, action))
            ipc.broadcast({"type": "history_list", "items": load_recent_history(state_dir, limit=10)})

    try:
        if args.backend == "antigravity":
            print(f"Starting ClipAgent on Google Antigravity SDK (mode={args.ag_mode})...")
            await run_antigravity_daemon(
                tracker=tracker,
                gatekeeper=gatekeeper,
                stitcher=stitcher,
                executor=executor,
                mode=args.ag_mode,
                ollama_model=args.ollama_model,
                enable_screenpipe_mcp=args.screenpipe_mcp,
                todoist_token=os.environ.get("TODOIST_API_TOKEN", ""),
                poll_interval=args.interval,
            )
            return 0

        router = IntentRouter(
            backend=select_backend(args.backend, model=args.model, ollama_model=args.ollama_model)
        )
        mode_desc = "double Cmd+C + screenshots" if args.double_copy else "every Cmd+C + screenshots"
        print(
            f"ClipAgent watching macOS clipboard ({mode_desc}, backend={router.backend_name}, "
            f"model={args.model or os.environ.get('GEMINI_MODEL') or DEFAULT_GEMINI_MODEL}, "
            f"email={rt['email_target']}, calendar={rt['calendar_target']}, issues={rt['issue_target']}, "
            f"dry_run={args.dry_run}). Press Ctrl+C to stop."
        )
        while True:
            while not cmd_queue.empty():
                try:
                    cmd = cmd_queue.get_nowait()
                except queue.Empty:
                    break
                cmd_type = str(cmd.get("type") or "")
                if cmd_type == "toggle_pause":
                    cur = load_user_settings(state_dir)
                    updated = save_user_settings(state_dir, paused=not bool(cur["paused"]))
                    if ipc is not None:
                        ipc.broadcast({"type": "status", "paused": bool(updated["paused"])})
                elif cmd_type == "undo":
                    undo_res = await asyncio.to_thread(executor.undo_last_action)
                    if ipc is not None:
                        ipc.broadcast(format_done_event(None, undo_res))
                        ipc.broadcast({"type": "history_list", "items": load_recent_history(state_dir, limit=10)})
                elif cmd_type == "history_request":
                    q_str = str(cmd.get("query") or "")
                    if ipc is not None:
                        ipc.broadcast(
                            {"type": "history_list", "items": load_recent_history(state_dir, limit=12, query=q_str)}
                        )
                elif cmd_type == "pin_toggle":
                    item_dict = cmd.get("item")
                    item_id = str(cmd.get("item_id") or "")
                    should_pin = bool(cmd.get("pin", True))
                    if should_pin and isinstance(item_dict, dict):
                        pin_history_item(state_dir, item_dict)
                    elif item_id:
                        unpin_history_item(state_dir, item_id)
                    if ipc is not None:
                        ipc.broadcast({"type": "history_list", "items": load_recent_history(state_dir, limit=12)})
                elif cmd_type == "act_now":
                    dyn = _resolve_runtime_settings(
                        state_dir,
                        args.email_target,
                        args.calendar_target,
                        args.issue_target,
                        args.github_repo,
                        args.linear_team,
                        getattr(args, "note_target", None),
                        getattr(args, "obsidian_vault", None),
                    )
                    executor.set_targets(
                        email_target=dyn["email_target"],
                        calendar_target=dyn["calendar_target"],
                        issue_target=dyn["issue_target"],
                        note_target=dyn["note_target"],
                        github_repo=dyn["github_repo"],
                        linear_team=dyn["linear_team"],
                        obsidian_vault=dyn["obsidian_vault"],
                    )
                    try:
                        res = await asyncio.to_thread(
                            run_clipboard_now,
                            probe=probe,
                            gatekeeper=gatekeeper,
                            stitcher=stitcher,
                            router=router,
                            executor=executor,
                            on_thinking=_emit_thinking,
                            on_result=_emit_result,
                        )
                        _print_pipeline_summary(res, as_json=args.json)
                    except Exception as exc:
                        print(f"[ClipAgent Warning] Failed to act on clipboard: {exc}")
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
                elif cmd_type in {"prompt_submit", "refine_submit"}:
                    instruction = str(cmd.get("instruction") or "").strip()
                    selected_text = str(cmd.get("selected_text") or "")
                    dropped_text = str(cmd.get("dropped_text") or "")
                    dropped_image_path = str(cmd.get("dropped_image_path") or "")
                    dropped_label = str(cmd.get("dropped_label") or "")
                    include_screen = bool(cmd.get("include_screen"))
                    source_app_override = str(cmd.get("source_app") or "")
                    previous_output = str(cmd.get("previous_output") or "")
                    is_voice = bool(cmd.get("is_voice"))
                    if not (
                        instruction
                        or selected_text
                        or dropped_text
                        or dropped_image_path
                        or include_screen
                        or previous_output
                    ):
                        continue
                    dyn = _resolve_runtime_settings(
                        state_dir,
                        args.email_target,
                        args.calendar_target,
                        args.issue_target,
                        args.github_repo,
                        args.linear_team,
                        getattr(args, "note_target", None),
                        getattr(args, "obsidian_vault", None),
                    )
                    executor.set_targets(
                        email_target=dyn["email_target"],
                        calendar_target=dyn["calendar_target"],
                        issue_target=dyn["issue_target"],
                        note_target=dyn["note_target"],
                        github_repo=dyn["github_repo"],
                        linear_team=dyn["linear_team"],
                        obsidian_vault=dyn["obsidian_vault"],
                    )
                    try:
                        res = await asyncio.to_thread(
                            run_inline_prompt,
                            instruction,
                            probe=probe,
                            gatekeeper=gatekeeper,
                            stitcher=stitcher,
                            router=router,
                            executor=executor,
                            on_thinking=_emit_thinking,
                            on_result=_emit_result,
                            selected_text=selected_text,
                            dropped_text=dropped_text,
                            dropped_image_path=dropped_image_path,
                            dropped_label=dropped_label,
                            include_screen=include_screen,
                            source_app_override=source_app_override,
                            previous_output=previous_output,
                            is_voice=is_voice,
                            state_dir=state_dir,
                        )
                        _print_pipeline_summary(res, as_json=args.json)
                    except Exception as exc:
                        print(f"[ClipAgent Warning] Failed to run inline prompt: {exc}")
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

            polled = tracker.poll()
            if polled is not None:
                dyn = _resolve_runtime_settings(
                    state_dir,
                    args.email_target,
                    args.calendar_target,
                    args.issue_target,
                    args.github_repo,
                    args.linear_team,
                    getattr(args, "note_target", None),
                    getattr(args, "obsidian_vault", None),
                )
                if dyn["paused"]:
                    await asyncio.sleep(args.interval)
                    continue
                executor.set_targets(
                    email_target=dyn["email_target"],
                    calendar_target=dyn["calendar_target"],
                    issue_target=dyn["issue_target"],
                    note_target=dyn["note_target"],
                    github_repo=dyn["github_repo"],
                    linear_team=dyn["linear_team"],
                    obsidian_vault=dyn["obsidian_vault"],
                )
                snap, trig_mode = polled
                try:
                    res = await asyncio.to_thread(
                        _process_snapshot,
                        snap,
                        trigger_mode=trig_mode,
                        gatekeeper=gatekeeper,
                        stitcher=stitcher,
                        router=router,
                        executor=executor,
                        on_thinking=_emit_thinking,
                        on_result=_emit_result,
                    )
                    _print_pipeline_summary(res, as_json=args.json)
                except Exception as exc:
                    print(f"[ClipAgent Warning] Failed to process clipboard event: {exc}")
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "done",
                                "status": "error",
                                "title": "Action failed",
                                "subtitle": str(exc)[:68],
                                "can_undo": False,
                            }
                        )
            await asyncio.sleep(args.interval)
    finally:
        if ipc is not None:
            ipc.close()


def _add_target_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--email-target", choices=["auto", "apple-mail", "gmail", "both"], default="auto")
    p.add_argument("--calendar-target", choices=["auto", "apple-calendar", "gcal", "both"], default="auto")
    p.add_argument("--issue-target", choices=["auto", "github", "linear", "local"], default="auto")
    p.add_argument("--note-target", choices=["auto", "markdown", "apple-notes", "obsidian", "both"], default="auto")
    p.add_argument("--github-repo", default=None, help="GitHub owner/repo for crash issue drafts")
    p.add_argument("--linear-team", default=None, help="Linear team key for crash tickets")
    p.add_argument("--obsidian-vault", default=None, help="Obsidian vault directory path for note export")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clipagent",
        description="macOS Clipboard AI Agent Core Engine (UI decoupled)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    doc = sub.add_parser("doctor", help="Check native Swift clipprobe, Vertex Argon 4, and core configuration")
    doc.add_argument("--state-dir", default="~/.clipagent")
    doc.add_argument("--json", action="store_true", help="Output JSON report")

    sim = sub.add_parser("simulate", help="Test a sample copied string through the core harness")
    sim.add_argument("text", help="Sample clipboard text to classify and route")
    sim.add_argument("--app", default="Slack", help="Simulated source macOS application name")
    sim.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default="auto")
    sim.add_argument("--model", default=None, help="Model override (defaults to gemini-4-argon)")
    sim.add_argument("--ollama-model", default="gemma4:26b")
    _add_target_flags(sim)
    sim.add_argument("--execute", action="store_true", help="Execute action (default is safe dry-run)")
    sim.add_argument("--no-macos", action="store_true", help="Skip AppleScript/browser calls")
    sim.add_argument("--state-dir", default="~/.clipagent")
    sim.add_argument("--json", action="store_true")

    sim_img = sub.add_parser("simulate-image", help="Test a screenshot/image file through multimodal vision routing")
    sim_img.add_argument("image_path", help="Path to PNG/JPEG screenshot image")
    sim_img.add_argument("--app", default="Preview")
    sim_img.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default="auto")
    sim_img.add_argument("--model", default=None)
    sim_img.add_argument("--ollama-model", default="gemma4:26b")
    _add_target_flags(sim_img)
    sim_img.add_argument("--execute", action="store_true")
    sim_img.add_argument("--no-macos", action="store_true")
    sim_img.add_argument("--state-dir", default="~/.clipagent")
    sim_img.add_argument("--json", action="store_true")

    once = sub.add_parser("once", help="Read the live macOS clipboard (text or screenshot) once and run")
    once.add_argument("--backend", choices=["auto", "vertex", "gemini", "ollama", "rules"], default="auto")
    once.add_argument("--model", default=None)
    once.add_argument("--ollama-model", default="gemma4:26b")
    _add_target_flags(once)
    once.add_argument("--dry-run", action="store_true")
    once.add_argument("--no-macos", action="store_true")
    once.add_argument("--state-dir", default="~/.clipagent")
    once.add_argument("--json", action="store_true")

    watch = sub.add_parser("watch", help="Watch macOS clipboard and act on copies & screenshots")
    watch.add_argument("--double-copy", action="store_true", help="Trigger text on Cmd+C, Cmd+C")
    watch.add_argument(
        "--backend",
        choices=["auto", "vertex", "antigravity", "ollama", "gemini", "rules"],
        default="auto",
    )
    watch.add_argument("--ag-mode", choices=["vertex", "gemini", "ollama", "litert"], default="vertex")
    watch.add_argument("--model", default=None)
    watch.add_argument("--ollama-model", default="gemma4:26b")
    _add_target_flags(watch)
    watch.add_argument("--screenpipe-mcp", action="store_true")
    watch.add_argument("--dry-run", action="store_true")
    watch.add_argument("--no-macos", action="store_true")
    watch.add_argument("--interval", type=float, default=0.08)
    watch.add_argument("--companion-sock", default=None, help="Unix domain socket path for floating companion UI")
    watch.add_argument("--state-dir", default="~/.clipagent")
    watch.add_argument("--json", action="store_true")

    hist = sub.add_parser("history", help="Show recent ClipAgent audit log entries")
    hist.add_argument("--state-dir", default="~/.clipagent")
    hist.add_argument("--limit", type=int, default=10)

    undo = sub.add_parser("undo", help="Undo the most recent ClipAgent action")
    undo.add_argument("--no-macos", action="store_true")
    undo.add_argument("--state-dir", default="~/.clipagent")

    contacts = sub.add_parser("contacts", help="Manage and test contact name -> email resolution")
    contacts_sub = contacts.add_subparsers(dest="contacts_action", required=True)
    c_add = contacts_sub.add_parser("add", help="Save a contact alias in ~/.clipagent/contacts.json")
    c_add.add_argument("name")
    c_add.add_argument("email")
    c_add.add_argument("--state-dir", default="~/.clipagent")

    c_list = contacts_sub.add_parser("list", help="List saved contact aliases")
    c_list.add_argument("--state-dir", default="~/.clipagent")

    c_res = contacts_sub.add_parser("resolve", help="Resolve a person name via aliases + macOS Contacts.app")
    c_res.add_argument("query")
    c_res.add_argument("--no-macos", action="store_true")
    c_res.add_argument("--state-dir", default="~/.clipagent")

    prof = sub.add_parser("profile", help="Configure personal writing style & preferences (~/.clipagent/profile.md)")
    prof_sub = prof.add_subparsers(dest="profile_action", required=True)
    p_set = prof_sub.add_parser("set", help="Save personal style memory")
    p_set.add_argument("--name", default="")
    p_set.add_argument("--role", default="")
    p_set.add_argument("--tone", default="concise, friendly, direct")
    p_set.add_argument("--signoff", default="Best,")
    p_set.add_argument("--notes", default="")
    p_set.add_argument("--state-dir", default="~/.clipagent")

    p_show = prof_sub.add_parser("show", help="Display current personal style memory")
    p_show.add_argument("--state-dir", default="~/.clipagent")

    settings = sub.add_parser("settings", help="Configure default Email/Calendar/Issue/Note apps and Pause state")
    settings.add_argument("--email-target", choices=["apple-mail", "gmail", "both"], default=None)
    settings.add_argument("--calendar-target", choices=["apple-calendar", "gcal", "both"], default=None)
    settings.add_argument("--issue-target", choices=["github", "linear", "local"], default=None)
    settings.add_argument("--note-target", choices=["markdown", "apple-notes", "obsidian", "both"], default=None)
    settings.add_argument("--github-repo", default=None)
    settings.add_argument("--linear-team", default=None)
    settings.add_argument("--obsidian-vault", default=None)
    pause_grp = settings.add_mutually_exclusive_group()
    pause_grp.add_argument("--pause", action="store_true")
    pause_grp.add_argument("--resume", action="store_true")
    settings.add_argument("--state-dir", default="~/.clipagent")

    build_app = sub.add_parser("build-app", help="Package ClipAgent.app floating companion bundle")
    build_app.add_argument("--output", default=None, help="Destination path for ClipAgent.app")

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
            print("ClipAgent Core Engine Doctor")
            print("----------------------------")
            print(f"Native Swift clipprobe : {'OK' if report['native_clipprobe'] else 'MISSING'} ({report['native_clipprobe_path']})")
            print(f"Default LLM Model      : {report['default_model']}")
            print(f"Vertex AI (Argon 4)    : {'READY' if report['vertex_ready'] else 'UNCONFIGURED'} (project={report['vertex_project']}, adc={report['vertex_adc_present']})")
            print(f"GEMINI_API_KEY (.env)  : {'SET' if report['gemini_api_key_set'] else 'UNSET'}")
            print(f"Targets (Mail/Cal/Bug) : {report['email_target']} / {report['calendar_target']} / {report['issue_target']} (paused={report['paused']})")
            print(f"Style Memory           : {'SET' if report['profile_configured'] else 'DEFAULT'}")
            print(f"Saved Contact Aliases  : {report['contacts_aliases_count']}")
            print(f"Ollama binary / server : {report['ollama_binary'] or 'not found'} (running={report['ollama_server_reachable']})")
            print(f"Screenpipe server      : {'RUNNING' if report['screenpipe_server_reachable'] else 'OFFLINE (optional context)'}")
            print(f"Antigravity SDK        : {'INSTALLED' if report['antigravity_sdk'] else 'NOT INSTALLED (optional)'}")
        return 0

    if args.command in {"simulate", "simulate-image"}:
        state_dir = Path(args.state_dir).expanduser()
        rt = _resolve_runtime_settings(
            state_dir,
            args.email_target,
            args.calendar_target,
            args.issue_target,
            args.github_repo,
            args.linear_team,
            getattr(args, "note_target", None),
            getattr(args, "obsidian_vault", None),
        )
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

        gatekeeper = Gatekeeper()
        router = IntentRouter(
            backend=select_backend(args.backend, model=args.model, ollama_model=args.ollama_model)
        )
        executor = ActionExecutor(
            state_dir=state_dir,
            on_self_write=gatekeeper.mark_self_write,
            email_target=rt["email_target"],
            calendar_target=rt["calendar_target"],
            issue_target=rt["issue_target"],
            note_target=rt["note_target"],
            github_repo=rt["github_repo"],
            linear_team=rt["linear_team"],
            obsidian_vault=rt["obsidian_vault"],
            macos_integrations=not args.no_macos,
            dry_run=not args.execute,
        )
        res = _process_snapshot(
            snap,
            trigger_mode=trig,
            gatekeeper=gatekeeper,
            stitcher=ScreenpipeContextStitcher(state_dir=state_dir),
            router=router,
            executor=executor,
        )
        _print_pipeline_summary(res, as_json=args.json)
        return 0

    if args.command == "once":
        state_dir = Path(args.state_dir).expanduser()
        rt = _resolve_runtime_settings(
            state_dir,
            args.email_target,
            args.calendar_target,
            args.issue_target,
            args.github_repo,
            args.linear_team,
            getattr(args, "note_target", None),
            getattr(args, "obsidian_vault", None),
        )
        probe = MacOSPasteboardProbe()
        snap = probe.read()
        gatekeeper = Gatekeeper()
        router = IntentRouter(
            backend=select_backend(args.backend, model=args.model, ollama_model=args.ollama_model)
        )
        executor = ActionExecutor(
            state_dir=state_dir,
            on_self_write=gatekeeper.mark_self_write,
            email_target=rt["email_target"],
            calendar_target=rt["calendar_target"],
            issue_target=rt["issue_target"],
            note_target=rt["note_target"],
            github_repo=rt["github_repo"],
            linear_team=rt["linear_team"],
            obsidian_vault=rt["obsidian_vault"],
            macos_integrations=not args.no_macos,
            dry_run=args.dry_run,
        )
        res = _process_snapshot(
            snap,
            trigger_mode="once",
            gatekeeper=gatekeeper,
            stitcher=ScreenpipeContextStitcher(state_dir=state_dir),
            router=router,
            executor=executor,
        )
        _print_pipeline_summary(res, as_json=args.json)
        return 0

    if args.command == "history":
        audit_file = Path(args.state_dir).expanduser() / "audit.jsonl"
        if not audit_file.is_file():
            print("No ClipAgent actions recorded yet.")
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

    if args.command == "contacts":
        state_dir = Path(args.state_dir).expanduser()
        macos_ok = not getattr(args, "no_macos", False)
        resolver = ContactResolver(state_dir=state_dir, macos_contacts=macos_ok)
        if args.contacts_action == "add":
            resolver.add_alias(args.name, args.email)
            print(f"Saved contact: {args.name} -> {args.email}")
            return 0
        if args.contacts_action == "list":
            aliases = resolver.list_aliases()
            if not aliases:
                print("No saved contact aliases.")
            else:
                for name, addr in aliases.items():
                    print(f"{name} -> {addr}")
            return 0
        if args.contacts_action == "resolve":
            found = resolver.resolve(args.query)
            print(found or "(not found)")
            return 0 if found else 1

    if args.command == "profile":
        state_dir = Path(args.state_dir).expanduser()
        if args.profile_action == "set":
            path = save_user_profile(
                state_dir,
                name=args.name,
                role=args.role,
                tone=args.tone,
                signoff=args.signoff,
                notes=args.notes,
            )
            print(f"Saved personal style memory to {path}")
            return 0
        if args.profile_action == "show":
            ctx = load_profile_context(state_dir)
            print(ctx or "No profile configured yet.")
            return 0

    if args.command == "settings":
        state_dir = Path(args.state_dir).expanduser()
        paused_val: bool | None = True if args.pause else (False if args.resume else None)
        updated = save_user_settings(
            state_dir,
            paused=paused_val,
            email_target=args.email_target,
            calendar_target=args.calendar_target,
            issue_target=args.issue_target,
            note_target=args.note_target,
            github_repo=args.github_repo,
            linear_team=args.linear_team,
            obsidian_vault=args.obsidian_vault,
        )
        print(json.dumps(updated, indent=2))
        return 0

    if args.command == "build-app":
        dest = Path(args.output).expanduser() if args.output else None
        built = build_companion_app_bundle(dest)
        print(f"Built {built}")
        return 0

    if args.command == "watch":
        try:
            return asyncio.run(_watch_loop(args))
        except KeyboardInterrupt:
            print("\nClipAgent stopped.")
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
