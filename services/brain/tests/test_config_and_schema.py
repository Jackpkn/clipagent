"""Tests for PIME Brain configuration, domain models, and SQL schema."""

import os
import re
from pathlib import Path
import pytest
from pydantic import ValidationError

from pime_brain.config import BrainConfig, PrivacyTier, load_config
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


REQUIRED_TABLES = [
    "sources",
    "source_permissions",
    "events",
    "memories",
    "memory_evidence",
    "intent_hypotheses",
    "open_loops",
    "world_claims",
    "claim_evidence",
    "learning_topics",
    "notifications",
    "action_proposals",
    "audit_logs",
]


def test_load_config_initialization(tmp_path: Path):
    """load_config must create directories and 0600 auth_token on first run."""
    config = load_config(tmp_path)

    assert isinstance(config, BrainConfig)
    assert config.pime_dir == tmp_path
    assert config.postgres_port == 5433
    assert config.falkordb_port == 6380
    assert config.api_port == 8420
    assert config.postgres_host == "127.0.0.1"
    assert config.falkordb_host == "127.0.0.1"
    assert config.api_host == "127.0.0.1"

    # Verify directory structure
    assert (tmp_path / "skills" / "procedural").is_dir()
    assert (tmp_path / "briefs" / "topics").is_dir()
    assert (tmp_path / "drafts").is_dir()

    # Verify auth_token file and mode
    token_file = tmp_path / "auth_token"
    assert token_file.is_file()
    assert (token_file.stat().st_mode & 0o777) == 0o600
    token_val = token_file.read_text().strip()
    assert len(token_val) >= 32
    assert config.auth_token == token_val

    # Re-running load_config must preserve the existing token
    config2 = load_config(tmp_path)
    assert config2.auth_token == token_val


def test_domain_models_instantiation():
    """Verify domain Pydantic models initialize cleanly and reject invalid fields."""
    event_in = EventIn(
        source="browser_extension",
        event_type="web_page",
        domain_or_app="github.com",
        title="GitHub Home",
        content_text="Sample content",
        privacy_tier="local_only",
    )
    assert event_in.privacy_tier == "local_only"

    # Invalid privacy tier must fail validation
    with pytest.raises(ValidationError):
        EventIn(
            source="test",
            event_type="test",
            privacy_tier="invalid_tier",  # type: ignore[arg-type]
        )

    event_rec = EventRecord(
        source="test",
        event_type="test",
        dedupe_hash="abc123hash",
        privacy_tier="sanitized_cloud",
    )
    assert event_rec.dedupe_hash == "abc123hash"
    assert event_rec.consolidated_at is None

    mem = MemoryRecord(
        plane="semantic",
        summary="User is skilled in Python",
        detail="Observed 10 Python projects",
        confidence=0.95,
        embedding=[0.1] * 768,
        embedding_model="nomic-embed-text",
    )
    assert mem.plane == "semantic"
    assert mem.embedding is not None and len(mem.embedding) == 768

    hypothesis = IntentHypothesis(
        title="Relocate to Germany",
        latent_goal="Tech relocation with Blue Card",
        status="emerging",
        confidence=0.4,
    )
    assert hypothesis.status == "emerging"

    loop = OpenLoop(
        sanitized_query_or_url="https://example.com/visa",
        match_criteria="New quota announced",
    )
    assert loop.watch_type == "web_search"
    assert loop.status == "active"

    claim = WorldClaim(
        claim_text="Germany Opportunity Card has 6000 quota",
        verification_status="verified",
    )
    assert claim.verification_status == "verified"

    req = RetrieveRequest(query="visa options", max_privacy_tier="sanitized_cloud")
    assert req.query == "visa options"

    resp = RetrieveResponse(
        query="visa options",
        l0_brief="L0 brief text",
        l1_brief="L1 brief text",
        confirmed_facts=["Holds CS degree"],
    )
    assert resp.confirmed_facts == ["Holds CS degree"]

    notif = NotificationOut(
        title="Visa opportunity",
        summary="New visa opened",
        evidence_urls=["https://example.com"],
    )
    assert notif.status == "pending"

    proposal = ActionProposal(
        action_type="draft_plan",
        classification="ALLOW",
    )
    assert proposal.classification == "ALLOW"


def test_init_sql_schema_coverage():
    """Verify infra/init.sql defines all 13 required tables, vector(768) and tsvector."""
    # Look for infra/init.sql relative to worktree root
    repo_root = Path(__file__).resolve().parents[3]
    init_sql_path = repo_root / "infra" / "init.sql"

    assert init_sql_path.is_file(), f"infra/init.sql must exist at {init_sql_path}"
    content = init_sql_path.read_text().lower()

    # Extension check
    assert "create extension if not exists vector" in content

    # Check for all 13 required tables
    for table in REQUIRED_TABLES:
        pattern = rf"create\s+table\s+(if\s+not\s+exists\s+)?{table}\b"
        assert re.search(pattern, content), f"Missing table definition for {table}"

    # Check vector(768)
    assert "vector(768)" in content

    # Check tsvector
    assert "tsvector" in content

    # Check vector index (HNSW or IVFFlat)
    assert "hnsw" in content or "ivfflat" in content

    # Check tsvector index (GIN)
    assert "gin" in content
