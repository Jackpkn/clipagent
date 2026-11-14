"""Stdio Model Context Protocol (MCP) server for PIME Brain."""

import asyncio
import json
import os
from typing import Any, Literal
from uuid import UUID

from pime_brain.briefs import BriefCompiler
from pime_brain.config import BrainConfig, PrivacyTier, load_config
from pime_brain.db import PostgresMemoryStore
from pime_brain.forget import CascadingForgetter
from pime_brain.graph import BiTemporalGraphStore
from pime_brain.llm import ModelGateway
from pime_brain.models import EventIn, OpenLoop, RetrieveRequest
from pime_brain.reflector import System2Reflector
from pime_brain.retrieval import HybridRetriever


class BrainMcpService:
    """Core Python service backing MCP tool implementations."""

    def __init__(
        self,
        config: BrainConfig,
        store: PostgresMemoryStore,
        retriever: HybridRetriever,
        reflector: System2Reflector,
        forgetter: CascadingForgetter,
    ) -> None:
        self.config = config
        self.store = store
        self.retriever = retriever
        self.reflector = reflector
        self.forgetter = forgetter

        # Ensure MCP source permission is registered
        self.store.upsert_source_permission("mcp", default_privacy_tier="local_only")

    def memory_retrieve(
        self,
        query: str,
        max_privacy_tier: str = "local_only",
        top_k: int = 8,
    ) -> dict[str, Any]:
        """Retrieves verified context, confirmed facts, and active hypotheses."""
        tier: PrivacyTier = max_privacy_tier if max_privacy_tier in ("local_only", "sanitized_cloud", "public") else "local_only"
        req = RetrieveRequest(query=query, max_privacy_tier=tier, top_k=top_k)
        res = self.retriever.retrieve(req)
        return res.model_dump()

    def memory_record_note(
        self,
        text: str,
        title: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Records an explicit note as an immutable episodic observation."""
        ev = EventIn(
            source="mcp",
            event_type="note",
            title=title or "Personal Note",
            content_text=text,
            raw_payload={"tags": tags or []},
            privacy_tier="local_only",
        )
        rec, _ = self.store.ingest_event(ev)
        return {
            "status": "recorded",
            "event_id": str(rec.id),
            "title": rec.title,
        }

    def intent_inspect(self, status: str | None = None) -> list[dict[str, Any]]:
        """Inspects currently tracked latent intent hypotheses."""
        statuses = [status] if status else None
        intents = self.store.list_intent_hypotheses(statuses=statuses)
        return [i.model_dump() for i in intents]

    def intent_feedback(
        self,
        intent_id: str,
        action: str,
        note: str = "",
        edited_title: str | None = None,
        snooze_days: int = 30,
    ) -> dict[str, Any]:
        """Provides lifecycle feedback on an intent hypothesis (confirm, snooze, abandon, edit, reject)."""
        updated = self.reflector.apply_intent_feedback(
            intent_id=intent_id,
            action=action,
            note=note,
            edited_title=edited_title,
            snooze_days=snooze_days,
        )
        return updated.model_dump()

    def open_loop_create(
        self,
        watch_query: str,
        watch_type: str = "web_search",
        check_interval_hours: int = 24,
        intent_id: str | None = None,
    ) -> dict[str, Any]:
        """Creates an open loop trigger for future background research."""
        wt: Literal["web_search", "page_diff", "deadline"] = (
            watch_type if watch_type in ("web_search", "page_diff", "deadline") else "web_search"
        )
        loop = OpenLoop(
            intent_id=UUID(intent_id) if intent_id else None,
            watch_type=wt,
            sanitized_query_or_url=watch_query,
            cadence_hours=check_interval_hours,
        )
        loop = self.store.upsert_open_loop(loop)
        return {
            "status": "created",
            "open_loop_id": str(loop.id),
            "watch_query": loop.sanitized_query_or_url,
        }

    def memory_forget(self, scope_type: str, scope_value: str) -> dict[str, Any]:
        """Permanently forgets memories with cascading relational erasure."""
        if scope_type not in ("memory_id", "domain", "date_range"):
            raise ValueError(
                f"Invalid scope_type '{scope_type}'. Must be one of: memory_id, domain, date_range"
            )
        counts = self.forgetter.forget(scope_type, scope_value)  # type: ignore[arg-type]
        return {
            "status": "forgotten",
            "scope_type": scope_type,
            "scope_value": scope_value,
            "deleted_counts": counts,
        }


def create_mcp_server(
    service: BrainMcpService | None = None,
    config: BrainConfig | None = None,
    *,
    gateway: ModelGateway | None = None,
    store: PostgresMemoryStore | None = None,
    graph: BiTemporalGraphStore | None = None,
) -> Any:
    """Creates and configures the MCP server with 6 tools."""
    cfg = config or load_config()

    if service is None:
        st = store or PostgresMemoryStore(config=cfg)
        gr = graph or BiTemporalGraphStore(config=cfg)
        bc = BriefCompiler(pime_dir=cfg.pime_dir, store=st, graph=gr)
        test_mode = os.environ.get("PIME_TEST_MODE", "").lower() in ("1", "true", "yes")
        gw = gateway or ModelGateway(config=cfg, test_mode=test_mode)
        refl = System2Reflector(
            config=cfg,
            store=st,
            graph=gr,
            gateway=gw,
            brief_compiler=bc,
        )
        retr = HybridRetriever(
            config=cfg,
            store=st,
            graph=gr,
            gateway=gw,
            brief_compiler=bc,
        )
        forg = CascadingForgetter(
            config=cfg,
            store=st,
            graph=gr,
            brief_compiler=bc,
        )
        srv = BrainMcpService(
            config=cfg,
            store=st,
            retriever=retr,
            reflector=refl,
            forgetter=forg,
        )
    else:
        srv = service
        gw = getattr(service.retriever, "gateway", None)

    try:
        from mcp.server.mcpserver import MCPServer
        server = MCPServer("pime-brain")
    except ImportError:  # pragma: no cover
        from mcp.server.fastmcp import FastMCP
        server = FastMCP("pime-brain")

    # Store references for inspection/testing
    server._pime_service = srv
    server._pime_gateway = gw

    @server.tool()
    async def memory_retrieve(
        query: str,
        max_privacy_tier: str = "local_only",
        top_k: int = 8,
    ) -> dict[str, Any]:
        """Retrieve verified context, confirmed facts, active hypotheses, and procedural skills."""
        return srv.memory_retrieve(query=query, max_privacy_tier=max_privacy_tier, top_k=top_k)

    @server.tool()
    async def memory_record_note(
        text: str,
        title: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Record an explicit personal note into episodic memory."""
        return srv.memory_record_note(text=text, title=title, tags=tags)

    @server.tool()
    async def intent_inspect(status: str | None = None) -> list[dict[str, Any]]:
        """Inspect current active and emerging latent intent hypotheses."""
        return srv.intent_inspect(status=status)

    @server.tool()
    async def intent_feedback(
        intent_id: str,
        action: str,
        note: str = "",
        edited_title: str | None = None,
        snooze_days: int = 30,
    ) -> dict[str, Any]:
        """Provide user feedback (confirm, snooze, abandon, edit, reject) on an intent hypothesis."""
        return srv.intent_feedback(
            intent_id=intent_id,
            action=action,
            note=note,
            edited_title=edited_title,
            snooze_days=snooze_days,
        )

    @server.tool()
    async def open_loop_create(
        watch_query: str,
        watch_type: str = "web_search",
        check_interval_hours: int = 24,
        intent_id: str | None = None,
    ) -> dict[str, Any]:
        """Register an open loop future watch trigger for background research."""
        return srv.open_loop_create(
            watch_query=watch_query,
            watch_type=watch_type,
            check_interval_hours=check_interval_hours,
            intent_id=intent_id,
        )

    @server.tool()
    async def memory_forget(scope_type: str, scope_value: str) -> dict[str, Any]:
        """Permanently forget memories by domain, memory_id, or date_range with cascading erasure."""
        return srv.memory_forget(scope_type=scope_type, scope_value=scope_value)

    return server


def run_stdio(
    server: Any | None = None,
    service: BrainMcpService | None = None,
    config: BrainConfig | None = None,
    *,
    gateway: ModelGateway | None = None,
) -> None:
    """Runs MCP server over stdio transport."""
    srv = server or create_mcp_server(service=service, config=config, gateway=gateway)
    if hasattr(srv, "run_stdio_async"):
        asyncio.run(srv.run_stdio_async())
    elif hasattr(srv, "run"):  # pragma: no cover
        srv.run()
