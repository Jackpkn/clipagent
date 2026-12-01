"""Domain schemas for PIME Brain."""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4
from pydantic import BaseModel, Field

from pime_brain.config import PrivacyTier

MemoryPlane = Literal["episodic", "semantic", "learning", "cognitive", "social"]
MemoryStatus = Literal["active", "dormant", "outdated", "corrected", "deleted"]
IntentStatus = Literal[
    "emerging",
    "active",
    "confirmed",
    "dormant",
    "completed",
    "abandoned",
    "rejected",
    "expired",
]
WatchType = Literal["web_search", "page_diff", "deadline"]
OpenLoopStatus = Literal["active", "paused", "completed", "cancelled"]
ClaimStatus = Literal["verified", "unverified", "contradicted"]
NotificationStatus = Literal["pending", "delivered", "confirmed", "dismissed", "snoozed"]
ActionClassification = Literal["ALLOW", "ASK", "DENY"]
ActionClientTarget = Literal["tori", "mcp", "internal"]
ActionProposalStatus = Literal[
    "pending_approval", "approved", "rejected", "executed", "denied"
]


class EventIn(BaseModel):
    """Raw observation event submitted from collector surfaces."""

    source: str
    event_type: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    domain_or_app: str = ""
    title: str = ""
    content_text: str = ""
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    privacy_tier: PrivacyTier = "local_only"


class EventRecord(BaseModel):
    """Persisted event observation in Postgres."""

    id: UUID = Field(default_factory=uuid4)
    source: str
    event_type: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    ingested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    dedupe_hash: str
    privacy_tier: PrivacyTier = "local_only"
    domain_or_app: str = ""
    title: str = ""
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    content_text: str = ""
    consolidated_at: datetime | None = None


class MemoryRecord(BaseModel):
    """Consolidated memory unit across cognitive planes."""

    id: UUID = Field(default_factory=uuid4)
    plane: MemoryPlane = "semantic"
    privacy_tier: PrivacyTier = "local_only"
    summary: str
    detail: str = ""
    status: MemoryStatus = "active"
    confidence: float = 1.0
    embedding: list[float] | None = None
    embedding_model: str = "nomic-embed-text"
    first_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    superseded_by: UUID | None = None


class IntentHypothesis(BaseModel):
    """Latent user goal or intent hypothesis backed by evidence."""

    id: UUID = Field(default_factory=uuid4)
    title: str
    latent_goal: str
    privacy_tier: PrivacyTier = "local_only"
    status: IntentStatus = "emerging"
    confidence: float = 0.5
    supporting_evidence: list[dict[str, Any]] = Field(default_factory=list)
    contradictory_evidence: list[dict[str, Any]] = Field(default_factory=list)
    related_entities: list[str] = Field(default_factory=list)
    first_observed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_observed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    reassessment_date: datetime | None = None
    user_feedback_note: str = ""


class OpenLoop(BaseModel):
    """Trigger schedule for future external web watches."""

    id: UUID = Field(default_factory=uuid4)
    intent_id: UUID | None = None
    watch_type: WatchType = "web_search"
    sanitized_query_or_url: str
    match_criteria: str = ""
    cadence_hours: int = 24
    last_checked_at: datetime | None = None
    next_check_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_content_hash: str = ""
    quiet_cooldown_until: datetime | None = None
    status: OpenLoopStatus = "active"


class WorldClaim(BaseModel):
    """External world claim or policy rule discovered during watches."""

    id: UUID = Field(default_factory=uuid4)
    claim_text: str
    verification_status: ClaimStatus = "unverified"
    confidence: float = 0.5
    source_url: str = ""
    source_publication_date: datetime | None = None
    observed_timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    embedding: list[float] | None = None
    embedding_model: str = "nomic-embed-text"


class RetrieveRequest(BaseModel):
    """Zero-LLM deterministic hybrid retrieval request."""

    query: str
    max_privacy_tier: PrivacyTier = "local_only"
    top_k: int = 10
    as_of: datetime | None = None
    sources: list[str] | None = None


class RetrieveResponse(BaseModel):
    """Hybrid retrieval structured response."""

    query: str
    l0_brief: str = ""
    l1_brief: str = ""
    confirmed_facts: list[str] = Field(default_factory=list)
    active_hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    world_claims: list[dict[str, Any]] = Field(default_factory=list)
    procedural_skills: list[dict[str, Any]] = Field(default_factory=list)
    recent_events: list[dict[str, Any]] = Field(default_factory=list)


class NotificationOut(BaseModel):
    """Proactive watch notification card surfaced to client surfaces."""

    id: UUID = Field(default_factory=uuid4)
    open_loop_id: UUID | None = None
    intent_id: UUID | None = None
    title: str
    summary: str
    evidence_urls: list[str] = Field(default_factory=list)
    status: NotificationStatus = "pending"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    acted_at: datetime | None = None


class ActionProposal(BaseModel):
    """Proposed side-effect action governed by independent policy."""

    id: UUID = Field(default_factory=uuid4)
    action_type: str
    source_trusted: bool = True
    target_scope: str = ""
    classification: ActionClassification = "ASK"
    policy_rule_reason: str = ""
    client_target: ActionClientTarget = "internal"
    status: ActionProposalStatus = "pending_approval"
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resolved_at: datetime | None = None
