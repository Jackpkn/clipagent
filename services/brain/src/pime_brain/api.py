"""FastAPI HTTP service for PIME Brain runtime."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hmac
import logging
import os
from pathlib import Path
import secrets
import threading
from typing import Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, ValidationError

from pime_brain.briefs import BriefCompiler
from pime_brain.config import BrainConfig, PrivacyTier, load_config
from pime_brain.db import PostgresMemoryStore
from pime_brain.forget import CascadingForgetter
from pime_brain.graph import BiTemporalGraphStore
from pime_brain.llm import ModelGateway
from pime_brain.models import (
    ActionProposal,
    EventIn,
    IntentHypothesis,
    MemoryRecord,
    NotificationOut,
    OpenLoop,
    RetrieveRequest,
    RetrieveResponse,
)
from pime_brain.policy import PolicyEngine
from pime_brain.reflector import System2Reflector
from pime_brain.retrieval import HybridRetriever
from pime_brain.watcher import OpenLoopWatcher

logger = logging.getLogger("pime_brain.api")


def load_or_create_token(token_path: Path | str) -> str:
    """Loads existing auth token or atomically creates a 32-byte secret with strict 0600 permissions."""
    path = Path(token_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.is_file():
        try:
            path.chmod(0o600)
        except Exception:
            pass
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token

    new_token = secrets.token_hex(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{new_token}\n")
    try:
        path.chmod(0o600)
    except Exception:
        pass
    return new_token


class ResolveActionRequest(BaseModel):
    decision: Literal["approve", "reject"]


class NotificationAckRequest(BaseModel):
    status: str = "confirmed"


class IntentFeedbackRequest(BaseModel):
    action: str
    note: str | None = None
    edited_title: str | None = None
    snooze_days: int = 30


class OpenLoopCreateRequest(BaseModel):
    sanitized_query_or_url: str
    watch_type: Literal["web_search", "page_diff", "deadline"] = "web_search"
    match_criteria: str = ""
    cadence_hours: int = 24
    intent_id: UUID | None = None


class AskRequest(BaseModel):
    query: str
    max_privacy_tier: PrivacyTier = "local_only"
    as_of: datetime | None = None


class SourcePermissionUpdateRequest(BaseModel):
    allowed: bool = True
    paused: bool = False
    default_privacy_tier: PrivacyTier = "local_only"
    retention_days: int = 90
    description: str = ""


class DirectMemoryRequest(BaseModel):
    summary: str = Field(..., min_length=1)
    detail: str = ""
    plane: Literal["semantic", "learning", "cognitive", "episodic", "social", "procedural"] = "semantic"
    privacy_tier: PrivacyTier = "local_only"
    confidence: float = Field(default=0.98, ge=0.0, le=1.0)
    source: str = "tori_explicit"


class RecentEventsRequest(BaseModel):
    sources: list[str] | None = None
    query: str = ""
    hours: int | None = Field(default=None, ge=1, le=24 * 365)
    max_privacy_tier: PrivacyTier = "local_only"
    limit: int = Field(default=15, ge=1, le=100)


def create_app(
    config: BrainConfig | None = None,
    store: PostgresMemoryStore | None = None,
    graph: BiTemporalGraphStore | None = None,
    gateway: ModelGateway | None = None,
    brief_compiler: BriefCompiler | None = None,
    reflector: System2Reflector | None = None,
    retriever: HybridRetriever | None = None,
    watcher: OpenLoopWatcher | None = None,
    policy: PolicyEngine | None = None,
    forgetter: CascadingForgetter | None = None,
    start_scheduler: bool = False,
    scheduler_interval_seconds: float = 3600.0,
) -> FastAPI:
    """Builds and configures the FastAPI memory runtime application."""
    cfg = config or load_config()

    # Determine auth token
    auth_token = cfg.auth_token
    auth_file = cfg.pime_dir / "auth_token"
    token_file = cfg.pime_dir / "brain.token"
    if not auth_token:
        if auth_file.is_file():
            auth_token = load_or_create_token(auth_file)
        else:
            auth_token = load_or_create_token(token_file)

    # Initialize store, graph, compiler, reflector, retriever, watcher, policy, forgetter if not injected
    st = store or PostgresMemoryStore(config=cfg)
    gr = graph or BiTemporalGraphStore(config=cfg)
    bc = brief_compiler or BriefCompiler(pime_dir=cfg.pime_dir, store=st, graph=gr)
    test_mode = os.environ.get("PIME_TEST_MODE", "").lower() in ("1", "true", "yes")
    gw = gateway or ModelGateway(config=cfg, test_mode=test_mode)
    refl = reflector or System2Reflector(
        config=cfg,
        store=st,
        graph=gr,
        gateway=gw,
        brief_compiler=bc,
    )
    retr = retriever or HybridRetriever(
        config=cfg,
        store=st,
        graph=gr,
        gateway=gw,
        brief_compiler=bc,
    )
    wat = watcher or OpenLoopWatcher(
        config=cfg,
        store=st,
        graph=gr,
        gateway=gw,
        retriever=retr,
    )
    pol = policy or PolicyEngine(store=st)
    forg = forgetter or CascadingForgetter(
        config=cfg,
        store=st,
        graph=gr,
        brief_compiler=bc,
    )

    _consolidation_lock = threading.Lock()
    _consolidation_wake: asyncio.Event | None = None

    def _pending_event_sample() -> set[str]:
        sample: set[str] = set()
        for tier in ("local_only", "sanitized_cloud", "public"):
            for rec in st.list_unconsolidated_events(tier, limit=15):
                sample.add(str(rec.id))
        return sample

    def _run_consolidation_and_briefs(batch_limit: int = 15) -> dict[str, Any]:
        with _consolidation_lock:
            report = refl.run_consolidation_cycle(batch_limit=batch_limit)
            bc.compile_all()
            return report

    def _run_scheduler_consolidation_pass() -> bool:
        before_sample = _pending_event_sample()
        if not before_sample:
            return False
        _run_consolidation_and_briefs(batch_limit=15)
        after_sample = _pending_event_sample()
        return bool(after_sample) and after_sample != before_sample

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal _consolidation_wake
        if store is None:
            await asyncio.to_thread(st.ensure_schema)
        scheduler_task: asyncio.Task[None] | None = None
        if start_scheduler:
            _consolidation_wake = asyncio.Event()
            try:
                debounce_seconds = max(
                    0.05, float(os.environ.get("PIME_CONSOLIDATION_DEBOUNCE_SECONDS", "10.0"))
                )
            except ValueError:
                debounce_seconds = 10.0
            if scheduler_interval_seconds > 0:
                debounce_seconds = min(debounce_seconds, float(scheduler_interval_seconds))

            try:
                startup_delay = max(
                    0.0, float(os.environ.get("PIME_SCHEDULER_STARTUP_DELAY_SECONDS", "3.0"))
                )
            except ValueError:
                startup_delay = 3.0
            if scheduler_interval_seconds > 0:
                startup_delay = min(startup_delay, float(scheduler_interval_seconds))

            async def _scheduler_loop():
                if startup_delay > 0:
                    try:
                        await asyncio.sleep(startup_delay)
                    except asyncio.CancelledError:
                        return
                try:
                    if _consolidation_wake is not None:
                        _consolidation_wake.clear()
                    more_pending = await asyncio.to_thread(_run_scheduler_consolidation_pass)
                    if more_pending and _consolidation_wake is not None:
                        _consolidation_wake.set()
                    await asyncio.to_thread(wat.check_due_loops)
                except asyncio.CancelledError:
                    return
                except Exception as e:
                    logger.exception("Error in startup reflection/watch check: %s", e)

                while True:
                    try:
                        woken = False
                        if _consolidation_wake is not None:
                            try:
                                await asyncio.wait_for(
                                    _consolidation_wake.wait(),
                                    timeout=scheduler_interval_seconds,
                                )
                                woken = True
                            except asyncio.TimeoutError:
                                woken = False
                        else:
                            await asyncio.sleep(scheduler_interval_seconds)

                        if woken:
                            await asyncio.sleep(debounce_seconds)
                            if _consolidation_wake is not None:
                                _consolidation_wake.clear()
                        more_pending = await asyncio.to_thread(_run_scheduler_consolidation_pass)
                        if more_pending and _consolidation_wake is not None:
                            _consolidation_wake.set()
                        await asyncio.to_thread(wat.check_due_loops)
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logger.exception("Error in background reflection/watch loop: %s", e)

            scheduler_task = asyncio.create_task(_scheduler_loop())

        yield

        if scheduler_task is not None:
            scheduler_task.cancel()
            try:
                await scheduler_task
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="PIME Brain Service",
        description="Personal Intelligence Memory & Latent-Intent Runtime",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.gateway = gw
    app.state.store = st
    app.state.graph = gr
    app.state.reflector = refl
    app.state.retriever = retr
    app.state.watcher = wat
    app.state.policy = pol
    app.state.forgetter = forg

    def verify_bearer_auth(request: Request) -> None:
        """Enforces valid Bearer token authentication on protected endpoints."""
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing Bearer token",
            )
        provided_token = auth_header.split(" ", 1)[1].strip()
        if not hmac.compare_digest(provided_token.encode("utf-8"), auth_token.encode("utf-8")):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing Bearer token",
            )

    # ------------------------------------------------------------------------
    # Public Liveness / Health Check
    # ------------------------------------------------------------------------

    @app.get("/v1/health")
    def health_check() -> dict[str, Any]:
        """Liveness check and core metrics."""
        return {
            "status": "healthy",
            "service": "pime-brain",
            "events_count": st.count_events(),
            "memories_count": st.count_memories(),
        }

    # ------------------------------------------------------------------------
    # Ingestion & Consolidation
    # ------------------------------------------------------------------------

    @app.post("/v1/events", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(verify_bearer_auth)])
    async def ingest_events(request: Request) -> dict[str, Any]:
        """Ingests raw observation events (single EventIn or batch)."""
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid JSON body: {exc}")

        raw_events: list[dict[str, Any]] = []

        if isinstance(body, list):
            raw_events = body
        elif isinstance(body, dict):
            if "events" in body and isinstance(body["events"], list):
                raw_events = body["events"]
            else:
                raw_events = [body]
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request body must be a JSON object or array")

        ingested_ids: list[str] = []
        for raw in raw_events:
            if not isinstance(raw, dict):
                raise HTTPException(status_code=422, detail="Event item must be an object")
            try:
                ev = EventIn(**raw)
            except (ValidationError, TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            rec, _ = st.ingest_event(ev)
            ingested_ids.append(str(rec.id))

        if ingested_ids and _consolidation_wake is not None:
            _consolidation_wake.set()

        return {
            "status": "accepted",
            "count": len(ingested_ids),
            "event_ids": ingested_ids,
        }

    @app.post("/v1/consolidate", dependencies=[Depends(verify_bearer_auth)])
    def consolidate() -> dict[str, Any]:
        """Triggers a System 2 reflection consolidation cycle and briefs update."""
        report = _run_consolidation_and_briefs(batch_limit=50)
        return {
            "status": "consolidated",
            "report": report,
        }

    # ------------------------------------------------------------------------
    # Retrieval & Question Answering
    # ------------------------------------------------------------------------

    @app.post("/v1/context/retrieve", dependencies=[Depends(verify_bearer_auth)])
    def retrieve_context(req: RetrieveRequest) -> RetrieveResponse:
        """Zero-LLM deterministic hybrid memory retrieval."""
        return retr.retrieve(req)

    @app.post("/v1/ask", dependencies=[Depends(verify_bearer_auth)])
    def ask_memory(req: AskRequest) -> dict[str, Any]:
        """Grounded synthesis Q&A over memory and briefs."""
        return retr.ask(query=req.query, max_privacy_tier=req.max_privacy_tier, as_of=req.as_of)

    @app.get("/v1/briefs/{level:path}", dependencies=[Depends(verify_bearer_auth)])
    def get_brief(level: str) -> Response:
        """Retrieves compiled Markdown briefs (L0, L1, or topics/<slug>)."""
        clean_level = level.strip().lower()
        if clean_level in ("l0", "briefs/l0"):
            content = bc.render_l0()
            return PlainTextResponse(content)
        elif clean_level in ("l1", "briefs/l1"):
            content = bc.render_l1()
            return PlainTextResponse(content)
        elif clean_level.startswith("topics/"):
            slug = clean_level.split("/", 1)[1]
            candidate = bc.topics_dir / f"{slug}.md"
            if not candidate.is_file():
                candidate = bc.topics_dir / f"intent_{slug}.md"
            if not candidate.is_file():
                raise HTTPException(status_code=404, detail=f"Topic dossier '{slug}' not found")
            return PlainTextResponse(candidate.read_text(encoding="utf-8"))
        else:
            raise HTTPException(status_code=400, detail=f"Invalid brief level: '{level}'")

    # ------------------------------------------------------------------------
    # Intent Hypotheses & Feedback
    # ------------------------------------------------------------------------

    @app.get("/v1/intents", dependencies=[Depends(verify_bearer_auth)])
    def list_intents(status: str | None = None) -> list[IntentHypothesis]:
        """Lists latent intent hypotheses with optional status filter."""
        statuses = [status] if status else None
        return st.list_intent_hypotheses(statuses=statuses)

    @app.post("/v1/intents/{intent_id}/feedback", dependencies=[Depends(verify_bearer_auth)])
    def intent_feedback(intent_id: str, req: IntentFeedbackRequest) -> IntentHypothesis:
        """Applies lifecycle feedback (confirm, snooze, abandon, edit, reject)."""
        try:
            return refl.apply_intent_feedback(
                intent_id=intent_id,
                action=req.action,
                note=req.note or "",
                edited_title=req.edited_title,
                snooze_days=req.snooze_days,
            )
        except ValueError as exc:
            if "not found" in str(exc).lower():
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    # ------------------------------------------------------------------------
    # Open Loops & Watch Triggers
    # ------------------------------------------------------------------------

    @app.get("/v1/open_loops", dependencies=[Depends(verify_bearer_auth)])
    def list_open_loops(status: str | None = None) -> list[OpenLoop]:
        """Lists scheduled open loop watch triggers."""
        return st.list_open_loops(status=status)

    @app.post("/v1/open_loops", dependencies=[Depends(verify_bearer_auth)])
    def create_open_loop(req: OpenLoopCreateRequest) -> OpenLoop:
        """Creates a new external watch trigger."""
        loop = OpenLoop(
            intent_id=req.intent_id,
            watch_type=req.watch_type,
            sanitized_query_or_url=req.sanitized_query_or_url,
            match_criteria=req.match_criteria,
            cadence_hours=req.cadence_hours,
        )
        return st.upsert_open_loop(loop)

    @app.post("/v1/open_loops/{loop_id}/draft", dependencies=[Depends(verify_bearer_auth)])
    def generate_draft(loop_id: str) -> dict[str, Any]:
        """Generates an action plan draft in ~/.pime/drafts/."""
        try:
            draft_path = wat.generate_draft_plan(loop_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
        content = draft_path.read_text(encoding="utf-8") if draft_path.is_file() else ""
        return {
            "status": "draft_created",
            "draft_path": str(draft_path),
            "content": content,
        }

    @app.post("/v1/watch/check", dependencies=[Depends(verify_bearer_auth)])
    def check_watches() -> dict[str, Any]:
        """Executes scheduled external research watch checks."""
        notifs = wat.check_due_loops()
        return {
            "checked": len(notifs),
            "notifications": [n.model_dump() for n in notifs],
        }

    # ------------------------------------------------------------------------
    # Notifications & Alerts
    # ------------------------------------------------------------------------

    @app.get("/v1/notifications", dependencies=[Depends(verify_bearer_auth)])
    def list_notifications(status: str | None = None, limit: int = 50) -> list[NotificationOut]:
        """Lists proactive notifications surfaced for client HUDs."""
        return st.list_recent_notifications(limit=limit, status=status)

    @app.post("/v1/notifications/{notification_id}/ack", dependencies=[Depends(verify_bearer_auth)])
    def ack_notification(notification_id: str, req: NotificationAckRequest) -> dict[str, Any]:
        """Acknowledges or dismisses a proactive watch notification."""
        st.mark_notification_read(notification_id, status=req.status)
        return {"status": "acknowledged", "notification_id": notification_id}

    # ------------------------------------------------------------------------
    # Memories & Cascading Forget
    # ------------------------------------------------------------------------

    @app.get("/v1/memory", dependencies=[Depends(verify_bearer_auth)])
    def list_memories(
        plane: str | None = None,
        status: str | None = "active",
        privacy_tier: PrivacyTier = "local_only",
        limit: int = 100,
    ) -> list[MemoryRecord]:
        """Lists memories respecting privacy tier, plane, and status filters."""
        return st.list_memories(
            plane=plane,
            status=status,
            max_privacy_tier=privacy_tier,
            limit=limit,
        )

    @app.post("/v1/memories/direct", dependencies=[Depends(verify_bearer_auth)])
    def save_direct_memory(req: DirectMemoryRequest) -> dict[str, Any]:
        """Immediately persists a confirmed memory or learned rule and refreshes L0 briefs."""
        from pime_brain.scrubber import scrub_secrets

        clean_summary = scrub_secrets(req.summary).strip()
        clean_detail = scrub_secrets(req.detail).strip()
        if not clean_summary:
            raise HTTPException(status_code=400, detail="summary cannot be empty")

        now_dt = datetime.now(timezone.utc)
        ev = EventIn(
            source=req.source or "tori_explicit",
            event_type="feedback_rule" if req.plane == "procedural" else "explicit_memory",
            timestamp=now_dt,
            domain_or_app="tori",
            title=clean_summary[:120],
            content_text=f"{clean_summary}\n{clean_detail}".strip(),
            raw_payload={"plane": req.plane, "explicit": True},
            privacy_tier=req.privacy_tier,
        )
        ev_rec, _ = st.ingest_event(ev)

        emb: list[float] | None = None
        try:
            emb = gw.embed(f"{clean_summary} {clean_detail}".strip())
        except Exception:
            emb = None

        db_plane: Literal["episodic", "semantic", "learning", "cognitive", "social"] = (
            "learning" if req.plane == "procedural" else req.plane
        )
        mem = MemoryRecord(
            plane=db_plane,
            privacy_tier=req.privacy_tier,
            summary=clean_summary,
            detail=clean_detail,
            status="active",
            confidence=req.confidence,
            embedding=emb,
            embedding_model=cfg.embedding_model if emb is not None else None,
            first_seen_at=now_dt,
            last_seen_at=now_dt,
        )
        saved = st.insert_memory(mem, evidence_event_ids=[ev_rec.id])
        st.mark_events_consolidated([ev_rec.id])
        try:
            bc.compile_all()
        except Exception as exc:
            logger.debug("Brief recompile skipped after direct memory save: %s", exc)
        st.insert_audit_log(
            action="memory_save_direct",
            actor=req.source or "tori_explicit",
            details={"memory_id": str(saved.id), "plane": saved.plane, "summary": clean_summary[:160]},
        )
        return {
            "status": "saved",
            "memory_id": str(saved.id),
            "plane": saved.plane,
            "summary": saved.summary,
        }

    @app.post("/v1/events/recent", dependencies=[Depends(verify_bearer_auth)])
    def query_recent_events(req: RecentEventsRequest) -> dict[str, Any]:
        """Fast zero-LLM recency and source-filtered event recall for progressive disclosure."""
        from pime_brain.scrubber import scrub_secrets

        since_dt = (
            datetime.now(timezone.utc) - timedelta(hours=req.hours)
            if req.hours is not None
            else None
        )
        raw_events = st.list_recent_events(
            max_privacy_tier=req.max_privacy_tier,
            sources=req.sources,
            since=since_dt,
            limit=max(req.limit * 4, 60) if req.query.strip() else req.limit,
        )
        q_tokens = [tok for tok in req.query.lower().split() if len(tok) >= 2]
        items: list[dict[str, Any]] = []
        for ev in raw_events:
            combined = f"{ev.domain_or_app} {ev.title} {ev.content_text}".lower()
            if q_tokens and not any(tok in combined for tok in q_tokens):
                continue
            snippet = (ev.content_text or ev.title or "").strip()
            if len(snippet) > 300:
                snippet = snippet[:297].rstrip() + "..."
            title = (ev.title or ev.domain_or_app or ev.source).strip()
            if req.max_privacy_tier != "local_only":
                snippet = scrub_secrets(snippet)
                title = scrub_secrets(title)
            items.append(
                {
                    "id": str(ev.id),
                    "source": ev.source,
                    "event_type": ev.event_type,
                    "domain_or_app": ev.domain_or_app,
                    "timestamp": ev.timestamp.isoformat(),
                    "title": title,
                    "snippet": snippet,
                }
            )
            if len(items) >= req.limit:
                break
        return {"count": len(items), "events": items}

    @app.delete("/v1/memory/{scope_type}", dependencies=[Depends(verify_bearer_auth)])
    def forget_memory(scope_type: str, value: str) -> dict[str, Any]:
        """Cascades deletion across Postgres, FalkorDB graph, and briefs."""
        try:
            counts = forg.forget(scope_type, value)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        return {
            "status": "forgotten",
            "scope_type": scope_type,
            "scope_value": value,
            "deleted_counts": counts,
        }

    # ------------------------------------------------------------------------
    # Action Proposals & Approvals
    # ------------------------------------------------------------------------

    @app.get("/v1/actions/pending", dependencies=[Depends(verify_bearer_auth)])
    def list_pending_actions(limit: int = 50) -> list[ActionProposal]:
        """Lists action proposals awaiting human authorization."""
        return st.list_pending_action_proposals(limit=limit)

    @app.post("/v1/actions/{action_id}/resolve", dependencies=[Depends(verify_bearer_auth)])
    def resolve_action(action_id: str, req: ResolveActionRequest) -> ActionProposal:
        """Resolves an action proposal with approve or reject."""
        try:
            return pol.resolve_proposal(action_id, decision=req.decision)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
        except ValueError as exc:
            if "not found" in str(exc).lower():
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    # ------------------------------------------------------------------------
    # Source Permissions
    # ------------------------------------------------------------------------

    @app.get("/v1/sources/permissions", dependencies=[Depends(verify_bearer_auth)])
    def list_source_permissions() -> list[dict[str, Any]]:
        """Lists ingestion permissions and privacy tiers for registered event sources."""
        return st.list_source_permissions()

    @app.put("/v1/sources/permissions/{source}", dependencies=[Depends(verify_bearer_auth)])
    def update_source_permission(source: str, req: SourcePermissionUpdateRequest) -> dict[str, Any]:
        """Configures ingestion policy for an event source."""
        st.upsert_source_permission(
            source=source,
            allowed=req.allowed,
            paused=req.paused,
            default_privacy_tier=req.default_privacy_tier,
            retention_days=req.retention_days,
            description=req.description,
        )
        perm = st.get_source_permissions(source)
        return perm or {"source": source, "status": "updated"}

    return app
