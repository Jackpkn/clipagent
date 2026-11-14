"""PIME Brain package."""

from pime_brain.api import create_app, load_or_create_token
from pime_brain.briefs import BriefCompiler
from pime_brain.config import BrainConfig, PrivacyTier, load_config
from pime_brain.db import PostgresMemoryStore, create_in_memory_connection_factory
from pime_brain.forget import CascadingForgetter
from pime_brain.graph import (
    BiTemporalGraphStore,
    allowed_tiers_for,
    create_in_memory_graph,
)
from pime_brain.llm import (
    ModelGateway,
    OllamaOfflineForLocalTierError,
)
from pime_brain.mcp_server import BrainMcpService, create_mcp_server, run_stdio
from pime_brain.models import (
    ActionProposal,
    EventIn,
    EventRecord,
    IntentHypothesis,
    MemoryRecord,
    NotificationOut,
    OpenLoop,
    RetrieveRequest,
    RetrieveResponse,
    WorldClaim,
)
from pime_brain.policy import PolicyEngine
from pime_brain.reflector import (
    ConsolidationPatch,
    System2Reflector,
)
from pime_brain.retrieval import HybridRetriever
from pime_brain.scrubber import (
    compute_dedupe_hash,
    resolve_privacy_tier,
    scrub_payload,
    scrub_secrets,
)
from pime_brain.watcher import OpenLoopWatcher
from pime_brain.web_fetch import (
    fetch_sanitized_web_results,
    is_safe_public_url,
)

__version__ = "0.1.0"

__all__ = [
    "BrainConfig",
    "PrivacyTier",
    "load_config",
    "load_or_create_token",
    "ActionProposal",
    "EventIn",
    "EventRecord",
    "IntentHypothesis",
    "MemoryRecord",
    "NotificationOut",
    "OpenLoop",
    "RetrieveRequest",
    "RetrieveResponse",
    "WorldClaim",
    "PostgresMemoryStore",
    "create_in_memory_connection_factory",
    "BiTemporalGraphStore",
    "allowed_tiers_for",
    "create_in_memory_graph",
    "ModelGateway",
    "OllamaOfflineForLocalTierError",
    "BriefCompiler",
    "ConsolidationPatch",
    "System2Reflector",
    "HybridRetriever",
    "compute_dedupe_hash",
    "resolve_privacy_tier",
    "scrub_payload",
    "scrub_secrets",
    "OpenLoopWatcher",
    "fetch_sanitized_web_results",
    "is_safe_public_url",
    "PolicyEngine",
    "CascadingForgetter",
    "create_app",
    "BrainMcpService",
    "create_mcp_server",
    "run_stdio",
]
