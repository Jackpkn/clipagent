from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import socket
import sys
import time
from typing import Any, Callable
import urllib.request

from clipagent.actions import ActionExecutor
from clipagent.appbundle import build_companion_app_bundle
from clipagent.clipboard import ClipboardTracker, MacOSPasteboardProbe, default_probe_binary_path
from clipagent.companion_ipc import (
    CompanionIPCServer,
    build_copy_nudge_event,
    execute_agentic_route,
    format_done_event,
    run_inline_prompt,
)
from clipagent.env import load_project_env
from clipagent.gatekeeper import Gatekeeper
from clipagent.models import ActionResult, ClipboardSnapshot, EnrichedEvent, RouteDecision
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
    }


def collect_doctor_report(state_dir: Path | None = None) -> dict[str, Any]:
    root = (state_dir or default_state_dir()).expanduser()
    probe_bin = default_probe_binary_path()
    api_key = os.environ.get("GEMINI_API_KEY", "")
    vertex_adc = has_vertex_adc_file()
    vertex_ready = bool(vertex_adc or api_key.startswith("AQ."))
    active_model = os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    rt = _resolve_runtime_settings(root)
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
        "ollama_binary": shutil.which("ollama")
        or ("/opt/homebrew/bin/ollama" if Path("/opt/homebrew/bin/ollama").is_file() else None),
        "ollama_server_reachable": _probe_http("http://127.0.0.1:11434/api/tags"),
        "osascript_available": Path("/usr/bin/osascript").is_file(),
        "ready_for_zero_setup": True,
    }


def _process_snapshot(
    snapshot: ClipboardSnapshot,
    *,
    trigger_mode: str,
    gatekeeper: Gatekeeper,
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

    enriched = EnrichedEvent(snapshot=snapshot, trigger_mode=trigger_mode)
    decision, action = execute_agentic_route(
        enriched,
        router=router,
        executor=executor,
        source_app=snapshot.frontmost_app,
        on_thinking=on_thinking,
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


async def _watch_loop(args: argparse.Namespace) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)

    state_dir = Path(args.state_dir).expanduser()
    migrate_legacy_state_dir_if_needed(state_dir)
    pid_file = _claim_watcher_pid_file(state_dir)
    my_pid_str = str(os.getpid())
    parent_pid = getattr(args, "parent_pid", None)
    last_liveness_check = time.monotonic()

    rt = _resolve_runtime_settings(state_dir, args.calendar_target)
    last_seen_settings_mtime = _settings_mtime(state_dir)
    cmd_queue: queue.Queue[dict[str, Any]] = queue.Queue()
    ipc: CompanionIPCServer | None = None
    if getattr(args, "companion_sock", None):
        ipc = CompanionIPCServer(
            Path(args.companion_sock).expanduser(),
            on_command=cmd_queue.put,
        )
        ipc.start()
        ipc.broadcast({"type": "status", "paused": rt["paused"], "muted_apps": rt["ignored_apps"]})

    probe = MacOSPasteboardProbe()
    tracker = ClipboardTracker(probe=probe, double_copy=args.double_copy, image_single_copy=True)
    gatekeeper = Gatekeeper(custom_ignored_apps=rt["ignored_apps"])
    ask_first = bool(getattr(args, "ask_first", False))
    on_demand = bool(getattr(args, "on_demand", False))
    executor = ActionExecutor(
        state_dir=state_dir,
        on_self_write=gatekeeper.mark_self_write,
        calendar_target=rt["calendar_target"],
        macos_integrations=not args.no_macos,
        suppress_os_notifications=(ipc is not None),
        dry_run=args.dry_run,
    )

    def _emit_thinking(subtitle: str) -> None:
        if ipc is not None:
            ipc.broadcast({"type": "thinking", "subtitle": subtitle})

    def _emit_result(decision: RouteDecision, action: ActionResult) -> None:
        if ipc is not None:
            ipc.broadcast(format_done_event(decision, action))

    try:
        router = IntentRouter(
            backend=select_backend(args.backend, model=args.model, ollama_model=args.ollama_model)
        )
        if on_demand:
            mode_desc = "silent on-demand mode"
        elif ask_first:
            mode_desc = "ask-first on copy & screenshots"
        else:
            mode_desc = "double Cmd+C + screenshots" if args.double_copy else "every Cmd+C + screenshots"
        print(
            f"Tori watching macOS clipboard ({mode_desc}, backend={router.backend_name}, "
            f"model={args.model or os.environ.get('GEMINI_MODEL') or DEFAULT_GEMINI_MODEL}, "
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
                    synced = _resolve_runtime_settings(state_dir, args.calendar_target)
                    gatekeeper.set_custom_ignored_apps(synced["ignored_apps"])
                    executor.set_targets(calendar_target=synced["calendar_target"])
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "status",
                                "paused": bool(synced["paused"]),
                                "muted_apps": list(synced["ignored_apps"]),
                            }
                        )

            while not cmd_queue.empty():
                try:
                    cmd = cmd_queue.get_nowait()
                except queue.Empty:
                    break
                cmd_type = str(cmd.get("type") or "")
                if cmd_type == "reload_settings":
                    last_seen_settings_mtime = _settings_mtime(state_dir)
                    synced = _resolve_runtime_settings(state_dir, args.calendar_target)
                    gatekeeper.set_custom_ignored_apps(synced["ignored_apps"])
                    executor.set_targets(calendar_target=synced["calendar_target"])
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "status",
                                "paused": bool(synced["paused"]),
                                "muted_apps": list(synced["ignored_apps"]),
                            }
                        )
                elif cmd_type == "toggle_pause":
                    cur = load_user_settings(state_dir)
                    updated = save_user_settings(state_dir, paused=not bool(cur["paused"]))
                    last_seen_settings_mtime = _settings_mtime(state_dir)
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "status",
                                "paused": bool(updated["paused"]),
                                "muted_apps": list(updated.get("ignored_apps", [])),
                            }
                        )
                elif cmd_type == "mute_app":
                    app_to_mute = str(cmd.get("app") or "").strip()
                    if app_to_mute:
                        updated = save_user_settings(state_dir, ignore_app=app_to_mute)
                        gatekeeper.set_custom_ignored_apps(updated.get("ignored_apps", []))
                        if ipc is not None:
                            ipc.broadcast(
                                {
                                    "type": "status",
                                    "paused": bool(updated["paused"]),
                                    "muted_apps": list(updated.get("ignored_apps", [])),
                                }
                            )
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
                    if ipc is not None:
                        ipc.broadcast(
                            {
                                "type": "status",
                                "paused": bool(updated["paused"]),
                                "muted_apps": list(updated.get("ignored_apps", [])),
                            }
                        )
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
                elif cmd_type in {"nudge_action", "prompt_submit", "refine_submit"}:
                    instruction = str(cmd.get("instruction") or "").strip()
                    include_screen = bool(cmd.get("include_screen"))
                    source_app_override = str(cmd.get("source_app") or "")
                    previous_output = str(cmd.get("previous_output") or "")
                    is_voice = bool(cmd.get("is_voice"))
                    if not (instruction or include_screen or previous_output):
                        continue
                    dyn = _resolve_runtime_settings(state_dir, args.calendar_target)
                    executor.set_targets(calendar_target=dyn["calendar_target"])
                    try:
                        res = await asyncio.to_thread(
                            run_inline_prompt,
                            instruction,
                            probe=probe,
                            gatekeeper=gatekeeper,
                            router=router,
                            executor=executor,
                            on_thinking=_emit_thinking,
                            on_result=_emit_result,
                            include_screen=include_screen,
                            source_app_override=source_app_override,
                            previous_output=previous_output,
                            is_voice=is_voice,
                            state_dir=state_dir,
                        )
                        _print_pipeline_summary(res, as_json=args.json)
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

            polled = None if on_demand else tracker.poll()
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
                    try:
                        res = await asyncio.to_thread(
                            _process_snapshot,
                            snap,
                            trigger_mode=trig_mode,
                            gatekeeper=gatekeeper,
                            router=router,
                            executor=executor,
                            on_thinking=_emit_thinking,
                            on_result=_emit_result,
                        )
                        _print_pipeline_summary(res, as_json=args.json)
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

    settings = sub.add_parser("settings", help="Configure calendar target, muted apps, and pause state")
    settings.add_argument("--calendar-target", choices=["apple-calendar", "gcal", "both"], default=None)
    settings.add_argument("--ignore-app", default=None)
    settings.add_argument("--unignore-app", default=None)
    settings.add_argument("--clear-ignored-apps", action="store_true")
    pause_grp = settings.add_mutually_exclusive_group()
    pause_grp.add_argument("--pause", action="store_true")
    pause_grp.add_argument("--resume", action="store_true")
    settings.add_argument("--state-dir", default=DEFAULT_STATE_DIR_STR)

    build_app = sub.add_parser("build-app", help="Package Tori.app floating companion bundle")
    build_app.add_argument("--output", default=None)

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
                args.ignore_app is not None,
                args.unignore_app is not None,
                bool(args.clear_ignored_apps),
            ]
        )
        if not has_mutations:
            current = load_user_settings(state_dir)
            print(json.dumps(current, indent=2))
            return 0
        updated = save_user_settings(
            state_dir,
            paused=paused_val,
            calendar_target=args.calendar_target,
            ignore_app=args.ignore_app,
            unignore_app=args.unignore_app,
            clear_ignored_apps=bool(args.clear_ignored_apps),
        )
        _notify_running_watcher_settings_changed(state_dir)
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
            print("\nTori stopped.")
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
