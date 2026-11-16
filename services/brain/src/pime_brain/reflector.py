"""System 2 Reflection Cycle, Intent Lifecycle, and Patch Consolidation."""

from datetime import datetime, timedelta, timezone
import re
from typing import Any
from uuid import UUID, uuid4
from pydantic import BaseModel, Field, field_validator, model_validator

from pime_brain.briefs import BriefCompiler
from pime_brain.config import BrainConfig, PrivacyTier
from pime_brain.db import PostgresMemoryStore
from pime_brain.graph import BiTemporalGraphStore
from pime_brain.llm import ModelGateway, OllamaOfflineForLocalTierError
from pime_brain.models import (
    EventRecord,
    IntentHypothesis,
    IntentStatus,
    MemoryPlane,
    MemoryRecord,
    OpenLoop,
    WatchType,
)
from pime_brain.scrubber import scrub_secrets

from pathlib import Path
# ============================================================================
# LLM Consolidation Patch Schemas
# ============================================================================

_VALID_MEMORY_PLANES = frozenset({"episodic", "semantic", "learning", "cognitive", "social"})
_VALID_PRIVACY_TIERS = frozenset({"local_only", "sanitized_cloud", "public"})


def _coerce_memory_plane(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _VALID_MEMORY_PLANES:
            return norm
    return "semantic"


def _coerce_privacy_tier(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _VALID_PRIVACY_TIERS:
            return norm
    return "local_only"


def _sanitize_graph_identifier(value: str, *, default: str, upper: bool = False) -> str:
    """Normalizes LLM-emitted labels/rel_types to Cypher-safe [A-Za-z_][A-Za-z0-9_]*."""
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", (value or "").strip()).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        return default
    if cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned.upper() if upper else cleaned


def _sanitize_slug(value: str, fallback: str = "entity") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (value or "").strip().lower()).strip("_-")
    if cleaned:
        return cleaned
    fallback_clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", (fallback or "").strip().lower()).strip("_-")
    return fallback_clean or "entity"


class MemoryProposal(BaseModel):
    """Proposal for a consolidated memory record."""

    summary: str
    detail: str = ""
    plane: MemoryPlane = "semantic"
    privacy_tier: PrivacyTier = "local_only"
    confidence: float = 1.0
    supporting_event_ids: list[str] = Field(default_factory=list)
    supersedes_summary: str | None = None

    @field_validator("plane", mode="before")
    @classmethod
    def _validate_plane(cls, value: Any) -> str:
        return _coerce_memory_plane(value)

    @field_validator("privacy_tier", mode="before")
    @classmethod
    def _validate_privacy_tier(cls, value: Any) -> str:
        return _coerce_privacy_tier(value)


_VALID_INTENT_STATUSES = frozenset({
    "emerging", "active", "confirmed", "dormant", "completed", "abandoned", "rejected", "expired",
})
_VALID_WATCH_TYPES = frozenset({"web_search", "page_diff", "deadline"})


class GraphNodeProposal(BaseModel):
    """Proposal for a graph entity node."""

    label: str = "Entity"
    slug: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    privacy_tier: PrivacyTier = "local_only"

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        name = out.get("name") or out.get("title") or out.get("slug") or out.get("id") or "Entity"
        slug = out.get("slug") or out.get("id") or _sanitize_slug(str(name))
        out["name"] = str(name)
        out["slug"] = str(slug)
        if not out.get("label"):
            out["label"] = "Entity"
        return out

    @field_validator("privacy_tier", mode="before")
    @classmethod
    def _validate_privacy_tier(cls, value: Any) -> str:
        return _coerce_privacy_tier(value)


class GraphEdgeProposal(BaseModel):
    """Proposal for a bi-temporal graph relationship."""

    src_slug: str
    rel_type: str
    dst_slug: str
    confidence: float = 1.0
    privacy_tier: PrivacyTier = "local_only"
    exclusive_rel: bool = False
    source_event_id: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "src_slug" not in out:
            out["src_slug"] = out.get("src") or out.get("source") or out.get("from") or ""
        if "dst_slug" not in out:
            out["dst_slug"] = out.get("dst") or out.get("target") or out.get("to") or ""
        if "rel_type" not in out:
            out["rel_type"] = out.get("type") or out.get("relation") or out.get("rel") or "RELATED_TO"
        return out

    @field_validator("privacy_tier", mode="before")
    @classmethod
    def _validate_privacy_tier(cls, value: Any) -> str:
        return _coerce_privacy_tier(value)


class IntentProposal(BaseModel):
    """Proposal for user intent hypothesis update or emergence."""

    title: str
    latent_goal: str
    privacy_tier: PrivacyTier = "local_only"
    status: IntentStatus = "emerging"
    confidence: float = 0.5
    supporting_event_ids: list[str] = Field(default_factory=list)
    contradictory_event_ids: list[str] = Field(default_factory=list)
    related_entities: list[str] = Field(default_factory=list)
    reassessment_date: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("latent_goal"):
            out["latent_goal"] = out.get("goal") or out.get("description") or out.get("title") or ""
        return out

    @field_validator("status", mode="before")
    @classmethod
    def _validate_status(cls, value: Any) -> str:
        if isinstance(value, str) and value.strip().lower() in _VALID_INTENT_STATUSES:
            return value.strip().lower()
        return "emerging"

    @field_validator("privacy_tier", mode="before")
    @classmethod
    def _validate_privacy_tier(cls, value: Any) -> str:
        return _coerce_privacy_tier(value)


class OpenLoopProposal(BaseModel):
    """Proposal for a future watch trigger loop."""

    intent_title: str | None = None
    watch_type: WatchType = "web_search"
    sanitized_query_or_url: str
    match_criteria: str = ""
    cadence_hours: int = 24

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("sanitized_query_or_url"):
            out["sanitized_query_or_url"] = (
                out.get("query") or out.get("url") or out.get("title") or out.get("topic") or ""
            )
        return out

    @field_validator("watch_type", mode="before")
    @classmethod
    def _validate_watch_type(cls, value: Any) -> str:
        if isinstance(value, str) and value.strip().lower() in _VALID_WATCH_TYPES:
            return value.strip().lower()
        return "web_search"


class LearningTopicProposal(BaseModel):
    """Proposal for user concept mastery adjustment."""

    topic_slug: str
    concept_name: str
    mastery_delta: float = 0.0
    demonstrated_signals: list[dict[str, Any]] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if isinstance(data, str):
            return {"concept_name": data, "topic_slug": _sanitize_slug(data)}
        if not isinstance(data, dict):
            return data
        out = dict(data)
        concept = (
            out.get("concept_name")
            or out.get("topic")
            or out.get("name")
            or out.get("title")
            or out.get("subject")
            or out.get("topic_slug")
            or "topic"
        )
        slug = out.get("topic_slug") or out.get("slug") or _sanitize_slug(str(concept))
        out["concept_name"] = str(concept)
        out["topic_slug"] = _sanitize_slug(str(slug), fallback=str(concept))
        sigs = out.get("demonstrated_signals")
        if isinstance(sigs, list):
            out["demonstrated_signals"] = [
                s if isinstance(s, dict) else {"signal": str(s)} for s in sigs
            ]
        return out


class ProceduralSkillProposal(BaseModel):
    """Proposal for procedural skill guidance notes."""

    name: str
    slug: str
    privacy_tier: PrivacyTier = "local_only"
    triggers: list[str] = Field(default_factory=list)
    guidance: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if isinstance(data, str):
            return {"name": data, "slug": _sanitize_slug(data)}
        if not isinstance(data, dict):
            return data
        out = dict(data)
        name = out.get("name") or out.get("title") or out.get("skill") or out.get("slug") or "skill"
        slug = out.get("slug") or _sanitize_slug(str(name))
        out["name"] = str(name)
        out["slug"] = _sanitize_slug(str(slug), fallback=str(name))
        return out

    @field_validator("privacy_tier", mode="before")
    @classmethod
    def _validate_privacy_tier(cls, value: Any) -> str:
        return _coerce_privacy_tier(value)


class ConsolidationPatch(BaseModel):
    """Structured LLM extraction proposal for System 2 reflection."""

    memories: list[MemoryProposal] = Field(default_factory=list)
    graph_nodes: list[GraphNodeProposal] = Field(default_factory=list)
    graph_edges: list[GraphEdgeProposal] = Field(default_factory=list)
    intent_hypotheses: list[IntentProposal] = Field(default_factory=list)
    open_loops: list[OpenLoopProposal] = Field(default_factory=list)
    learning_topics: list[LearningTopicProposal] = Field(default_factory=list)
    procedural_skills: list[ProceduralSkillProposal] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_null_lists(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for key in (
            "memories",
            "graph_nodes",
            "graph_edges",
            "intent_hypotheses",
            "open_loops",
            "learning_topics",
            "procedural_skills",
        ):
            if out.get(key) is None:
                out[key] = []
        return out


# ============================================================================
# Heuristic Gate & Validation Helpers
# ============================================================================


def _is_valid_uuid(val: Any) -> bool:
    """Validates whether a value can be parsed as a UUID."""
    try:
        UUID(str(val))
        return True
    except (ValueError, AttributeError):
        return False


def _clamp_privacy_tier(proposed_tier: PrivacyTier, batch_tier: PrivacyTier) -> PrivacyTier:
    """Clamps proposed privacy tier to be at least as restrictive as the batch tier.

    Privacy lattice rank: local_only (2) > sanitized_cloud (1) > public (0).
    A local_only batch forces local_only. A sanitized_cloud batch clamps public -> sanitized_cloud.
    """
    rank: dict[str, int] = {"public": 0, "sanitized_cloud": 1, "local_only": 2}
    batch_r = rank.get(batch_tier, 2)
    prop_r = rank.get(proposed_tier, 0)
    effective_r = max(batch_r, prop_r)
    inv_rank: dict[int, PrivacyTier] = {0: "public", 1: "sanitized_cloud", 2: "local_only"}
    return inv_rank[effective_r]


def _cluster_sessions(events: list[EventRecord]) -> int:
    """Calculates count of distinct sessions across events.

    Uses session_id if present in raw_payload, or splits events separated
    by >30min or distinct (source, date/hour).
    """
    if not events:
        return 0

    explicit_sessions: set[str] = set()
    no_session_events: list[EventRecord] = []

    for e in events:
        sess = e.raw_payload.get("session_id")
        if sess:
            explicit_sessions.add(str(sess))
        else:
            no_session_events.append(e)

    if not no_session_events:
        return len(explicit_sessions)

    # Sort events without explicit session_id by timestamp
    no_session_events.sort(key=lambda x: x.timestamp)
    heuristic_sessions = 1
    for i in range(1, len(no_session_events)):
        delta = no_session_events[i].timestamp - no_session_events[i - 1].timestamp
        diff_source = no_session_events[i].source != no_session_events[i - 1].source
        if delta > timedelta(minutes=30) or diff_source:
            heuristic_sessions += 1

    return len(explicit_sessions) + heuristic_sessions


def _has_explicit_goal(events: list[EventRecord]) -> bool:
    """Checks whether any event carries explicit user goal expression."""
    for e in events:
        if e.raw_payload.get("explicit_user_intent") is True:
            return True
        if e.source in ("ai_chat", "tori_prompt"):
            text = (e.content_text + " " + e.title).lower()
            intent_keywords = [
                "i want to",
                "i need to",
                "help me prepare",
                "my goal is",
                "i have decided to",
                "apply for",
                "plan to",
            ]
            if any(phrase in text for phrase in intent_keywords):
                return True
    return False


# ============================================================================
# System 2 Reflector Engine
# ============================================================================


class System2Reflector:
    """System 2 async consolidation engine for memory planes, intent lifecycle, and briefs."""

    def __init__(
        self,
        config: BrainConfig,
        store: PostgresMemoryStore,
        graph: BiTemporalGraphStore,
        gateway: ModelGateway,
        brief_compiler: BriefCompiler | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.graph = graph
        self.gateway = gateway
        self.brief_compiler = brief_compiler

    def run_cycle(
        self,
        now: datetime | None = None,
        batch_limit: int = 50,
    ) -> dict[str, Any]:
        """Executes a reflection consolidation cycle across privacy tiers."""
        cycle_now = now or datetime.now(timezone.utc)
        tiers: list[PrivacyTier] = ["local_only", "sanitized_cloud", "public"]

        total_processed = 0
        tier_reports: dict[str, Any] = {}

        for tier in tiers:
            events = self.store.list_unconsolidated_events(tier, limit=batch_limit)
            if not events:
                tier_reports[tier] = {"status": "empty", "count": 0}
                continue

            try:
                # 1. Dispatch consolidation extraction via ModelGateway
                patch = self._extract_consolidation_patch(events, tier)

                # 2. Deterministic validation & state commit
                self._apply_consolidation_patch(patch, events, tier, cycle_now)

                # 3. Mark events consolidated only after successful validation and commit
                self.store.mark_events_consolidated([e.id for e in events])

                total_processed += len(events)
                tier_reports[tier] = {
                    "status": "completed",
                    "count": len(events),
                }

            except OllamaOfflineForLocalTierError as err:
                if tier == "local_only":
                    # Spec Section 5.3: Leave local_only unconsolidated when Ollama offline
                    tier_reports[tier] = {
                        "status": "deferred_ollama_offline",
                        "error": str(err),
                        "count": len(events),
                    }
                    continue
                else:
                    tier_reports[tier] = {"status": "error", "error": str(err)}
            except Exception as exc:
                tier_reports[tier] = {"status": "error", "error": str(exc)}

        # Recompile L0/L1 and topic briefs
        compiled_briefs: dict[str, Path] = {}
        if self.brief_compiler is not None:
            compiled_briefs = self.brief_compiler.compile_all()

        return {
            "processed_events": total_processed,
            "tiers": tier_reports,
            "compiled_briefs": {k: str(v) for k, v in compiled_briefs.items()},
        }

    run_consolidation_cycle = run_cycle

    def _extract_consolidation_patch(
        self,
        events: list[EventRecord],
        tier: PrivacyTier,
    ) -> ConsolidationPatch:
        """Invokes ModelGateway.complete_json with strict privacy tier enforcement."""
        event_lines: list[str] = [
            f"Consolidate the following {len(events)} events into memory, graph, intent, and learning updates:"
        ]
        for e in events:
            snippet = e.content_text[:300].strip().replace("\n", " ")
            event_lines.append(
                f"- ID: {e.id} | Source: {e.source} | Time: {e.timestamp.isoformat()} | "
                f"Title: {e.title} | Snippet: {snippet}"
            )

        prompt = "\n".join(event_lines)
        system_prompt = (
            "PIME Brain Reflector. Emit ONE compact minified ConsolidationPatch JSON (no newlines/indent):\n"
            '- memories (max 2): [{"summary":"<=15w","detail":"<=15w","plane":"semantic"|"episodic","supporting_event_ids":["<uuid>"]}]\n'
            '- graph_nodes (max 3): [{"label":"CamelCaseNoSpaces","slug":"lowercase_slug","name":"Name"}]\n'
            '- graph_edges (max 3): [{"src_slug":"...","rel_type":"UPPER_SNAKE_CASE","dst_slug":"...","source_event_id":"<uuid>"}]\n'
            '- intent_hypotheses: [] (or [{"title":"...","latent_goal":"<=15w","supporting_event_ids":["<uuid>"]}])\n'
            '- learning_topics: [] (or [{"topic_slug":"lowercase_slug","concept_name":"Topic"}])\n'
            "- open_loops: []\n"
            "- procedural_skills: []\n"
            "Copy exact event UUIDs into supporting_event_ids."
        )

        return self.gateway.complete_json(
            prompt=prompt,
            privacy_tier=tier,
            schema_model=ConsolidationPatch,
            system=system_prompt,
        )

    def _apply_consolidation_patch(
        self,
        patch: ConsolidationPatch,
        events: list[EventRecord],
        tier: PrivacyTier,
        now: datetime,
    ) -> None:
        """Validates and persists proposals from ConsolidationPatch."""
        events_by_id = {str(e.id): e for e in events}

        # 0. Precompute all embeddings for memories BEFORE performing ANY DB or graph mutations.
        # If Ollama is offline for local_only, OllamaOfflineForLocalTierError will raise here,
        # cleanly aborting the tier before any store or graph mutation occurs!
        precomputed_embeddings: list[list[float] | None] = []
        for mem_prop in patch.memories:
            emb: list[float] | None = None
            try:
                emb = self.gateway.embed(mem_prop.summary)
            except OllamaOfflineForLocalTierError:
                if tier == "local_only":
                    raise
                emb = None
            except Exception:
                emb = None
            precomputed_embeddings.append(emb)

        # 1. Persist Memories & Evidence
        for idx, mem_prop in enumerate(patch.memories):
            emb = precomputed_embeddings[idx]
            clamped_mem_tier = _clamp_privacy_tier(mem_prop.privacy_tier, tier)

            mem_record = MemoryRecord(
                plane=mem_prop.plane,
                privacy_tier=clamped_mem_tier,
                summary=mem_prop.summary,
                detail=mem_prop.detail,
                confidence=mem_prop.confidence,
                embedding=emb,
                first_seen_at=now,
                last_seen_at=now,
            )

            # Deterministically filter valid event IDs present in batch
            valid_supporting_eids = [
                str(eid)
                for eid in mem_prop.supporting_event_ids
                if str(eid) in events_by_id and _is_valid_uuid(eid)
            ]

            # Check superseding
            if mem_prop.supersedes_summary:
                existing_mems = self.store.list_memories(
                    max_privacy_tier=tier,
                    status="active",
                    plane=mem_prop.plane,
                )
                matching_old = [
                    m for m in existing_mems
                    if mem_prop.supersedes_summary.lower() in m.summary.lower()
                ]
                if matching_old:
                    self.store.supersede_memory(
                        matching_old[0].id,
                        mem_record,
                        evidence_event_ids=valid_supporting_eids,
                    )
                    continue

            self.store.insert_memory(
                mem_record,
                evidence_event_ids=valid_supporting_eids,
            )

        # 2. Persist Graph Nodes & Edges
        for node_prop in patch.graph_nodes:
            clamped_node_tier = _clamp_privacy_tier(node_prop.privacy_tier, tier)
            safe_label = _sanitize_graph_identifier(node_prop.label, default="Entity")
            safe_slug = _sanitize_slug(node_prop.slug, fallback=node_prop.name)
            safe_name = (node_prop.name or safe_slug).strip() or safe_slug
            self.graph.upsert_node(
                label=safe_label,
                slug=safe_slug,
                name=safe_name,
                aliases=node_prop.aliases,
                privacy_tier=clamped_node_tier,
            )

        for edge_prop in patch.graph_edges:
            clamped_edge_tier = _clamp_privacy_tier(edge_prop.privacy_tier, tier)
            safe_src_slug = _sanitize_slug(edge_prop.src_slug)
            safe_dst_slug = _sanitize_slug(edge_prop.dst_slug)
            safe_rel_type = _sanitize_graph_identifier(
                edge_prop.rel_type, default="RELATED_TO", upper=True
            )
            # Ensure endpoints exist
            if not self.graph.get_node(safe_src_slug):
                self.graph.upsert_node(
                    "Entity", safe_src_slug, safe_src_slug, privacy_tier=clamped_edge_tier
                )
            if not self.graph.get_node(safe_dst_slug):
                self.graph.upsert_node(
                    "Entity", safe_dst_slug, safe_dst_slug, privacy_tier=clamped_edge_tier
                )

            src_ev_id = edge_prop.source_event_id
            if not src_ev_id or str(src_ev_id) not in events_by_id or not _is_valid_uuid(src_ev_id):
                src_ev_id = str(events[0].id) if events else "system2_reflector"

            self.graph.assert_edge(
                src_slug=safe_src_slug,
                rel_type=safe_rel_type,
                dst_slug=safe_dst_slug,
                valid_at=now,
                source_event_id=src_ev_id,
                confidence=edge_prop.confidence,
                privacy_tier=clamped_edge_tier,
                exclusive_rel=edge_prop.exclusive_rel,
            )

        # 3. Intent Hypotheses & Heuristic Gating (Review Focus #2)
        for intent_prop in patch.intent_hypotheses:
            clamped_intent_tier = _clamp_privacy_tier(intent_prop.privacy_tier, tier)
            existing = self.store.find_intent_by_title(intent_prop.title)

            if existing is not None:
                # --- UPDATE EXISTING INTENT ---
                # A. Contradictions: append without deleting supporting history & decay confidence
                valid_contra_eids = [
                    str(cid)
                    for cid in intent_prop.contradictory_event_ids
                    if str(cid) in events_by_id and _is_valid_uuid(cid)
                ]
                if valid_contra_eids:
                    for cid in valid_contra_eids:
                        ev = events_by_id.get(cid)
                        existing.contradictory_evidence.append({
                            "event_id": str(cid),
                            "summary": ev.title if ev else "Contradicting observation",
                            "timestamp": ev.timestamp.isoformat() if ev else now.isoformat(),
                            "source": ev.source if ev else "observation",
                        })

                    # Monotonically decay confidence, floor at 0.05
                    new_conf = min(existing.confidence * 0.6, intent_prop.confidence)
                    if new_conf >= existing.confidence:
                        new_conf = existing.confidence - 0.2
                    existing.confidence = round(max(0.05, new_conf), 4)

                    # Transition to dormant if confidence drops below 0.25
                    if existing.confidence < 0.25 and existing.status in ("emerging", "active"):
                        existing.status = "dormant"

                # B. Supporting evidence: append without duplicate event_ids
                valid_sup_eids = [
                    str(sid)
                    for sid in intent_prop.supporting_event_ids
                    if str(sid) in events_by_id and _is_valid_uuid(sid)
                ]
                if valid_sup_eids:
                    existing_sup_ids = {
                        str(e.get("event_id")) for e in existing.supporting_evidence
                    }
                    for sid in valid_sup_eids:
                        if sid not in existing_sup_ids:
                            ev = events_by_id.get(sid)
                            existing.supporting_evidence.append({
                                "event_id": str(sid),
                                "summary": ev.title if ev else "Supporting observation",
                                "timestamp": ev.timestamp.isoformat() if ev else now.isoformat(),
                                "source": ev.source if ev else "observation",
                            })

                existing.last_observed_at = now
                self.store.upsert_intent_hypothesis(existing)

            else:
                # --- NEW INTENT HYPOTHESIS ---
                # Heuristic gate: evaluate supporting events across sessions
                supporting_evs = [
                    events_by_id[eid]
                    for eid in intent_prop.supporting_event_ids
                    if eid in events_by_id and _is_valid_uuid(eid)
                ]
                if not supporting_evs and events:
                    supporting_evs = list(events)

                distinct_sessions = _cluster_sessions(supporting_evs)
                explicit_goal = _has_explicit_goal(supporting_evs)

                # Gate check: require >= 3 distinct sessions OR explicit user goal
                if distinct_sessions < 3 and not explicit_goal:
                    # Single stray search session fails heuristic -> drop cleanly
                    continue

                # Review Focus #2: Auto-detected hypotheses ALWAYS start with status="emerging"
                new_status: IntentStatus = "emerging"
                conf = min(0.85, max(0.05, intent_prop.confidence))

                sup_evidence = [
                    {
                        "event_id": str(e.id),
                        "summary": e.title or e.content_text[:100],
                        "timestamp": e.timestamp.isoformat(),
                        "source": e.source,
                    }
                    for e in supporting_evs
                ]

                new_intent = IntentHypothesis(
                    title=intent_prop.title,
                    latent_goal=intent_prop.latent_goal,
                    privacy_tier=clamped_intent_tier,
                    status=new_status,
                    confidence=conf,
                    supporting_evidence=sup_evidence,
                    contradictory_evidence=[],
                    related_entities=intent_prop.related_entities,
                    first_observed_at=now,
                    last_observed_at=now,
                    reassessment_date=intent_prop.reassessment_date,
                )
                self.store.upsert_intent_hypothesis(new_intent)

        # 4. Open Loops
        for loop_prop in patch.open_loops:
            linked_intent: IntentHypothesis | None = None
            if loop_prop.intent_title:
                linked_intent = self.store.find_intent_by_title(loop_prop.intent_title)
                # If intent_title was specified but intent does not exist (e.g. dropped by heuristic gate),
                # do NOT create an orphaned open loop!
                if linked_intent is None:
                    continue
                # Require confidence >= 0.55 and active/emerging/confirmed status
                if (
                    linked_intent.status not in ("active", "confirmed", "emerging")
                    or linked_intent.confidence < 0.55
                ):
                    continue

            sanitized_target = scrub_secrets(loop_prop.sanitized_query_or_url)
            open_loop = OpenLoop(
                intent_id=linked_intent.id if linked_intent else None,
                watch_type=loop_prop.watch_type,
                sanitized_query_or_url=sanitized_target,
                match_criteria=loop_prop.match_criteria,
                cadence_hours=loop_prop.cadence_hours,
                next_check_at=now + timedelta(hours=loop_prop.cadence_hours),
                status="active",
            )
            self.store.upsert_open_loop(open_loop)

        # 5. Learning Topics
        for topic_prop in patch.learning_topics:
            self.store.upsert_learning_topic(
                topic_slug=topic_prop.topic_slug,
                concept_name=topic_prop.concept_name,
                mastery_delta=topic_prop.mastery_delta,
                demonstrated_signals=topic_prop.demonstrated_signals,
                gaps=topic_prop.gaps,
            )

        # 6. Procedural Skills
        if self.brief_compiler is not None:
            for skill_prop in patch.procedural_skills:
                clamped_skill_tier = _clamp_privacy_tier(skill_prop.privacy_tier, tier)
                self.brief_compiler.write_procedural_skill(
                    name=skill_prop.name,
                    slug=skill_prop.slug,
                    privacy_tier=clamped_skill_tier,
                    triggers=skill_prop.triggers,
                    guidance=skill_prop.guidance,
                )

    def apply_intent_feedback(
        self,
        intent_id: str | UUID,
        action: str,
        note: str = "",
        now: datetime | None = None,
        *,
        edited_title: str | None = None,
        snooze_days: int = 30,
    ) -> IntentHypothesis:
        """Applies explicit user feedback from HUD / CLI / MCP to an IntentHypothesis.

        Supported actions:
        - confirm: status -> 'confirmed', confidence -> max(conf, 0.9)
        - reject: status -> 'rejected', cancels linked open_loops
        - snooze: status -> 'dormant', reassessment_date -> now + snooze_days, snoozes linked open_loops
        - complete: status -> 'completed', completes linked open_loops
        - abandon: status -> 'abandoned'
        - edit: updates title (if provided), latent_goal/user_feedback_note (if note provided)
        """
        intent = self.store.get_intent_hypothesis(intent_id)
        if intent is None:
            raise ValueError(f"Intent hypothesis {intent_id} not found")

        feedback_now = now or datetime.now(timezone.utc)
        normalized_action = action.strip().lower()

        if normalized_action == "confirm":
            intent.status = "confirmed"
            intent.confidence = max(intent.confidence, 0.9)
        elif normalized_action == "reject":
            intent.status = "rejected"
            self.store.cancel_or_snooze_loops_for_intent(intent.id, status="cancelled")
        elif normalized_action == "snooze":
            intent.status = "dormant"
            snooze_delta = timedelta(days=snooze_days)
            intent.reassessment_date = feedback_now + snooze_delta
            self.store.cancel_or_snooze_loops_for_intent(
                intent.id,
                next_check_at=feedback_now + snooze_delta,
                quiet_cooldown_until=feedback_now + snooze_delta,
            )
        elif normalized_action == "complete":
            intent.status = "completed"
            self.store.cancel_or_snooze_loops_for_intent(intent.id, status="completed")
        elif normalized_action == "abandon":
            intent.status = "abandoned"
            self.store.cancel_or_snooze_loops_for_intent(intent.id, status="cancelled")
        elif normalized_action == "edit":
            if edited_title and edited_title.strip():
                intent.title = edited_title.strip()
            if note and note.strip():
                intent.latent_goal = note.strip()
        else:
            raise ValueError(f"Unknown action: {action!r}")

        if note:
            intent.user_feedback_note = note

        intent.last_observed_at = feedback_now
        return self.store.upsert_intent_hypothesis(intent)
