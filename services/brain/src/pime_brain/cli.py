"""Command-line interface for PIME Brain runtime."""

import argparse
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Sequence

from pime_brain.briefs import BriefCompiler
from pime_brain.config import BrainConfig, load_config
from pime_brain.db import PostgresMemoryStore
from pime_brain.forget import CascadingForgetter
from pime_brain.graph import BiTemporalGraphStore
from pime_brain.llm import ModelGateway
from pime_brain.mcp_server import BrainMcpService, create_mcp_server, run_stdio
from pime_brain.policy import PolicyEngine
from pime_brain.reflector import System2Reflector
from pime_brain.retrieval import HybridRetriever
from pime_brain.watcher import OpenLoopWatcher


def _tcp_reachable(host: str, port: int, timeout: float = 0.4) -> bool:
    """Returns True if host:port accepts a TCP connection within timeout."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _ensure_local_db_containers(cfg: BrainConfig, wait_seconds: float = 8.0) -> None:
    """Best-effort start of local Docker DB containers if loopback ports are closed."""
    missing: list[tuple[str, int, str]] = []
    loopback_hosts = {"127.0.0.1", "localhost", "::1"}
    if cfg.postgres_host in loopback_hosts and not _tcp_reachable(cfg.postgres_host, cfg.postgres_port):
        missing.append((cfg.postgres_host, cfg.postgres_port, "pime-postgres"))
    if cfg.falkordb_host in loopback_hosts and not _tcp_reachable(cfg.falkordb_host, cfg.falkordb_port):
        missing.append((cfg.falkordb_host, cfg.falkordb_port, "pime-falkordb"))
    if not missing:
        return

    docker_bin = shutil.which("docker")
    if not docker_bin:
        for candidate in (
            "/usr/local/bin/docker",
            "/opt/homebrew/bin/docker",
            "/Applications/Docker.app/Contents/Resources/bin/docker",
        ):
            if Path(candidate).is_file():
                docker_bin = candidate
                break
    if not docker_bin:
        return

    containers = [name for _, _, name in missing]
    try:
        res = subprocess.run(
            [docker_bin, "start", *containers],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0:
            return
    except Exception:
        return

    deadline = time.monotonic() + max(0.0, wait_seconds)
    while time.monotonic() < deadline:
        if all(_tcp_reachable(host, port) for host, port, _ in missing):
            return
        time.sleep(0.25)


def build_parser() -> argparse.ArgumentParser:
    """Builds CLI argument parser with subcommands."""
    parser = argparse.ArgumentParser(
        prog="pime-brain",
        description="Personal Intelligence Memory & Latent-Intent Brain Core CLI",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # serve
    serve_p = subparsers.add_parser("serve", help="Run the FastAPI memory runtime HTTP server")
    serve_p.add_argument("--host", default=None, help="Host to bind (default from config: 127.0.0.1)")
    serve_p.add_argument("--port", type=int, default=None, help="Port to bind (default from config: 8420)")
    serve_p.add_argument(
        "--no-scheduler",
        action="store_true",
        help="Disable background asyncio reflection and watch loop",
    )

    # mcp
    subparsers.add_parser("mcp", help="Run stdio MCP server for Claude, Cursor, and Antigravity")

    # consolidate
    subparsers.add_parser("consolidate", help="Run a System 2 reflection consolidation cycle once")

    # watch-once
    subparsers.add_parser("watch-once", help="Check and execute due open loop watches once")

    # collect
    collect_p = subparsers.add_parser("collect", help="Run local surface collectors (files, git, apps, zsh)")
    collect_p.add_argument(
        "--watch-dir",
        action="append",
        type=Path,
        default=None,
        help="Directory to index and watch for file modifications (repeatable)",
    )
    collect_p.add_argument(
        "--repo",
        action="append",
        type=Path,
        default=None,
        help="Git repository root to observe (repeatable)",
    )
    collect_p.add_argument(
        "--history-path",
        type=Path,
        default=None,
        help="Path to .zsh_history file (default: ~/.zsh_history)",
    )
    collect_p.add_argument(
        "--interval",
        type=float,
        default=15.0,
        help="Polling interval in seconds for periodic collector runs (default: 15.0)",
    )
    collect_p.add_argument(
        "--once",
        action="store_true",
        help="Run collectors once and exit",
    )

    return parser


def main(
    argv: Sequence[str] | None = None,
    connection_factory: Any = None,
    graph_client: Any = None,
    gateway: Any = None,
) -> int:
    """CLI main entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.subcommand:
        parser.print_help()
        return 0

    cfg = load_config()
    test_mode = os.environ.get("PIME_TEST_MODE", "").lower() in ("1", "true", "yes")
    gw = gateway or ModelGateway(config=cfg, test_mode=test_mode)

    if args.subcommand == "serve":
        import uvicorn
        from pime_brain.api import create_app

        host = args.host or cfg.api_host
        port = args.port or cfg.api_port
        if connection_factory is None:
            _ensure_local_db_containers(cfg)
        st = PostgresMemoryStore(config=cfg, connection_factory=connection_factory)
        if connection_factory is None:
            st.ensure_schema()
        gr = BiTemporalGraphStore(config=cfg, client=graph_client) if graph_client else BiTemporalGraphStore(config=cfg)
        app = create_app(
            config=cfg,
            store=st,
            graph=gr,
            gateway=gw,
            start_scheduler=not args.no_scheduler,
        )
        print(f"Starting PIME Brain server on http://{host}:{port}")
        uvicorn.run(app, host=host, port=port)
        return 0

    elif args.subcommand == "mcp":
        if connection_factory:
            st = PostgresMemoryStore(config=cfg, connection_factory=connection_factory)
            gr = BiTemporalGraphStore(config=cfg, client=graph_client) if graph_client else BiTemporalGraphStore(config=cfg)
            bc = BriefCompiler(pime_dir=cfg.pime_dir, store=st, graph=gr)
            refl = System2Reflector(config=cfg, store=st, graph=gr, gateway=gw, brief_compiler=bc)
            retr = HybridRetriever(config=cfg, store=st, graph=gr, gateway=gw, brief_compiler=bc)
            forg = CascadingForgetter(config=cfg, store=st, graph=gr, brief_compiler=bc)
            srv = BrainMcpService(config=cfg, store=st, retriever=retr, reflector=refl, forgetter=forg)
            run_stdio(service=srv, config=cfg, gateway=gw)
        else:
            _ensure_local_db_containers(cfg)
            PostgresMemoryStore(config=cfg).ensure_schema()
            run_stdio(config=cfg, gateway=gw)
        return 0

    elif args.subcommand == "consolidate":
        if connection_factory is None:
            _ensure_local_db_containers(cfg)
        st = PostgresMemoryStore(config=cfg, connection_factory=connection_factory)
        st.ensure_schema()
        gr = BiTemporalGraphStore(config=cfg, client=graph_client) if graph_client else BiTemporalGraphStore(config=cfg)
        bc = BriefCompiler(pime_dir=cfg.pime_dir, store=st, graph=gr)
        refl = System2Reflector(
            config=cfg,
            store=st,
            graph=gr,
            gateway=gw,
            brief_compiler=bc,
        )
        report = refl.run_cycle()
        bc.compile_all()
        print(f"Consolidation complete: {report}")
        return 0

    elif args.subcommand == "watch-once":
        if connection_factory is None:
            _ensure_local_db_containers(cfg)
        st = PostgresMemoryStore(config=cfg, connection_factory=connection_factory)
        st.ensure_schema()
        gr = BiTemporalGraphStore(config=cfg, client=graph_client) if graph_client else BiTemporalGraphStore(config=cfg)
        bc = BriefCompiler(pime_dir=cfg.pime_dir, store=st, graph=gr)
        retr = HybridRetriever(
            config=cfg,
            store=st,
            graph=gr,
            gateway=gw,
            brief_compiler=bc,
        )
        wat = OpenLoopWatcher(
            config=cfg,
            store=st,
            graph=gr,
            gateway=gw,
            retriever=retr,
        )
        notifs = wat.check_due_loops()
        print(f"Watch check complete: generated {len(notifs)} notifications")
        return 0

    elif args.subcommand == "collect":
        from pime_brain.collectors import CollectorDaemon

        watch_dirs = args.watch_dir or []
        repo_dirs = args.repo or []
        daemon = CollectorDaemon(
            config=cfg,
            watch_dirs=watch_dirs,
            repo_dirs=repo_dirs,
            history_path=args.history_path,
        )
        if args.once:
            try:
                stats = daemon.run_once()
                print(f"Collection complete: {stats}")
                return 0
            finally:
                daemon.close()
        else:
            stop_event = threading.Event()

            def _handle_signal(signum: int, frame: Any) -> None:
                stop_event.set()

            prev_sigint = None
            prev_sigterm = None
            try:
                prev_sigint = signal.signal(signal.SIGINT, _handle_signal)
                prev_sigterm = signal.signal(signal.SIGTERM, _handle_signal)
            except (ValueError, AttributeError):
                pass

            print(f"Starting collector daemon (polling every {args.interval}s)...")
            try:
                daemon.run_forever(stop_event=stop_event, interval_seconds=args.interval)
            except KeyboardInterrupt:
                pass
            finally:
                try:
                    if prev_sigint is not None:
                        signal.signal(signal.SIGINT, prev_sigint)
                    if prev_sigterm is not None:
                        signal.signal(signal.SIGTERM, prev_sigterm)
                except (ValueError, AttributeError):
                    pass
            return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
