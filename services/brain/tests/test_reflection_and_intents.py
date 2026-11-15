"""Tests for System 2 Reflection Cycle, Intent Lifecycle, and Markdown/SKILL.md Compiler."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
from unittest.mock import MagicMock
from uuid import UUID, uuid4
import pytest

from pime_brain.config import BrainConfig, load_config
from pime_brain.db import (
    PostgresMemoryStore,
    create_in_memory_connection_factory,
)
from pime_brain.graph import (
    BiTemporalGraphStore,
    create_in_memory_graph,
)
from pime_brain.llm import (
    ModelGateway,
    OllamaOfflineForLocalTierError,
)
from pime_brain.models import (
    EventIn,
    EventRecord,
    IntentHypothesis,
    MemoryRecord,
    OpenLoop,
)
from pime_brain.briefs import BriefCompiler
from pime_brain.reflector import (
    ConsolidationPatch,
    GraphEdgeProposal,
    GraphNodeProposal,
    IntentProposal,
    LearningTopicProposal,
    MemoryProposal,
    OpenLoopProposal,
    ProceduralSkillProposal,
    System2Reflector,
)


def is_service_connectable(host: str, port: int) -> bool:
    """Helper to check whether a service port is connectable."""
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except (OSError, PermissionError):
        return False


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mem_store(tmp_path: Path) -> PostgresMemoryStore:
    cfg = load_config(tmp_path)
    factory = create_in_memory_connection_factory()
    store = PostgresMemoryStore(config=cfg, connection_factory=factory)
    store.ensure_schema()
    # Configure default test sources
    store.upsert_source_permission("browser_search", allowed=True, default_privacy_tier="local_only")
    store.upsert_source_permission("browser_visit", allowed=True, default_privacy_tier="sanitized_cloud")
    store.upsert_source_permission("ai_chat", allowed=True, default_privacy_tier="local_only")
    store.upsert_source_permission("laptop_file", allowed=True, default_privacy_tier="local_only")
    store.upsert_source_permission("world_web", allowed=True, default_privacy_tier="public")
    return store


@pytest.fixture
def mem_graph() -> BiTemporalGraphStore:
    g = create_in_memory_graph("test_graph")
    return BiTemporalGraphStore(graph=g)


@pytest.fixture
def test_gateway(tmp_path: Path) -> ModelGateway:
    cfg = load_config(tmp_path)
    return ModelGateway(config=cfg, test_mode=True)


# ============================================================================
# Heuristic Gate & Intent Lifecycle Tests (Behaviors A, B, C)
# ============================================================================


def test_single_stray_search_session_fails_heuristic_and_spawns_zero_intents(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (a): A single stray search session fails the >= 3 distinct-session

    threshold and spawns zero intent hypotheses.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    # Ingest 2 search events in a single session
    t0 = datetime.now(timezone.utc)
    ev1, _ = mem_store.ingest_event(
        EventIn(
            source="browser_search",
            event_type="query",
            timestamp=t0,
            title="Germany freelance visa requirements",
            content_text="Search for German visa rules",
            raw_payload={"session_id": "session-1", "query": "Germany freelance visa requirements"},
            privacy_tier="local_only",
        )
    )
    ev2, _ = mem_store.ingest_event(
        EventIn(
            source="browser_search",
            event_type="query",
            timestamp=t0 + timedelta(minutes=5),
            title="Berlin Ausländerbehörde appointments",
            content_text="Search for Ausländerbehörde appointment slots",
            raw_payload={"session_id": "session-1", "query": "Berlin Ausländerbehörde appointments"},
            privacy_tier="local_only",
        )
    )

    # Gateway mock returns a patch proposing an intent hypothesis
    mock_patch = ConsolidationPatch(
        memories=[
            MemoryProposal(
                summary="User researched German freelance visa options",
                plane="semantic",
                privacy_tier="local_only",
                supporting_event_ids=[str(ev1.id), str(ev2.id)],
            )
        ],
        intent_hypotheses=[
            IntentProposal(
                title="Relocate to Germany on Freelance Visa",
                latent_goal="Move to Germany and work as a freelancer",
                privacy_tier="local_only",
                status="active",
                confidence=0.8,
                supporting_event_ids=[str(ev1.id), str(ev2.id)],
                related_entities=["germany", "visa"],
            )
        ],
    )

    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    result = reflector.run_cycle(now=t0 + timedelta(minutes=10))

    # Assert: Memories may be inserted, but intent hypothesis MUST be rejected by heuristic gate!
    intents = mem_store.list_intent_hypotheses()
    assert len(intents) == 0, "Single stray session must not spawn an intent hypothesis"

    # Events should still be marked consolidated because validation ran cleanly
    unconsolidated = mem_store.list_unconsolidated_events("local_only")
    assert len(unconsolidated) == 0


def test_three_sessions_spawn_emerging_intent_never_confirmed_automatically(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (b): 3+ sessions spawn an 'emerging' IntentHypothesis (never

    'confirmed' automatically) + structured supporting evidence.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    # 3 distinct search sessions separated by hours / session_ids
    base_t = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
    evs = []
    for i, title in enumerate([
        "Germany freelance visa documents",
        "Berlin health insurance for freelancers",
        "Cost of living in Berlin vs Munich",
    ]):
        ev, _ = mem_store.ingest_event(
            EventIn(
                source="browser_search",
                event_type="query",
                timestamp=base_t + timedelta(days=i),
                title=title,
                content_text=title,
                raw_payload={"session_id": f"sess-{i}", "query": title},
                privacy_tier="local_only",
            )
        )
        evs.append(ev)

    # LLM proposes intent with status="confirmed"
    mock_patch = ConsolidationPatch(
        intent_hypotheses=[
            IntentProposal(
                title="Relocate to Germany on Freelance Visa",
                latent_goal="Relocate to Germany and work as a freelancer",
                privacy_tier="local_only",
                status="confirmed",  # LLM tries to confirm directly
                confidence=0.85,
                supporting_event_ids=[str(e.id) for e in evs],
                related_entities=["germany", "freelance_visa"],
            )
        ]
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    result = reflector.run_cycle(now=base_t + timedelta(days=3))

    intents = mem_store.list_intent_hypotheses()
    assert len(intents) == 1
    intent = intents[0]
    assert intent.title == "Relocate to Germany on Freelance Visa"
    # Review Focus #2: Newly spawned auto-detected hypotheses ALWAYS start with status="emerging", NEVER "confirmed"
    assert intent.status == "emerging"
    assert len(intent.supporting_evidence) == 3
    for ev_item in intent.supporting_evidence:
        assert "event_id" in ev_item
        assert "timestamp" in ev_item
        assert "source" in ev_item


def test_explicit_ai_chat_goal_spawns_emerging_intent_even_single_session(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (b2): Explicit user goal expression in ai_chat/tori_prompt spawns

    an emerging IntentHypothesis even on a single session.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    t0 = datetime.now(timezone.utc)
    ev, _ = mem_store.ingest_event(
        EventIn(
            source="ai_chat",
            event_type="chat_message",
            timestamp=t0,
            title="Help me prepare my German freelance visa application",
            content_text="I have decided to apply for the German freelance visa by March 2027.",
            raw_payload={"explicit_user_intent": True, "prompt": "I want to apply for the German freelance visa"},
            privacy_tier="local_only",
        )
    )

    mock_patch = ConsolidationPatch(
        intent_hypotheses=[
            IntentProposal(
                title="German Freelance Visa Application",
                latent_goal="Apply for German freelance visa by March 2027",
                privacy_tier="local_only",
                status="active",
                confidence=0.9,
                supporting_event_ids=[str(ev.id)],
                related_entities=["germany", "visa"],
            )
        ]
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    result = reflector.run_cycle(now=t0 + timedelta(minutes=5))

    intents = mem_store.list_intent_hypotheses()
    assert len(intents) == 1
    assert intents[0].title == "German Freelance Visa Application"
    assert intents[0].status == "emerging"
    assert len(intents[0].supporting_evidence) == 1


def test_contradictory_signal_appends_contradictory_evidence_and_decays_confidence_without_erasing_history(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (c) & Review Focus #2:

    Contradictory signal appends to contradictory_evidence and monotonically
    decreases confidence WITHOUT deleting supporting evidence history.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    # 1. Seed existing intent with 3 supporting evidence items
    old_ev_id1 = str(uuid4())
    old_ev_id2 = str(uuid4())
    intent = IntentHypothesis(
        title="Move to Berlin",
        latent_goal="Relocate to Berlin",
        privacy_tier="local_only",
        status="active",
        confidence=0.8,
        supporting_evidence=[
            {"event_id": old_ev_id1, "summary": "Searched Berlin flats", "timestamp": "2026-11-01T10:00:00Z", "source": "browser_search"},
            {"event_id": old_ev_id2, "summary": "Searched Berlin visas", "timestamp": "2026-11-02T10:00:00Z", "source": "browser_search"},
        ],
        contradictory_evidence=[],
        related_entities=["berlin"],
    )
    mem_store.upsert_intent_hypothesis(intent)

    # 2. Ingest new contradicting event: user renewed lease in Bangalore
    t_contra = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    ev_contra, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            timestamp=t_contra,
            title="Bangalore Apartment Lease Renewal 2027.pdf",
            content_text="Signed lease agreement renewing rental in Bangalore for 24 months through 2028.",
            privacy_tier="local_only",
        )
    )

    # LLM proposes contradiction delta
    mock_patch = ConsolidationPatch(
        intent_hypotheses=[
            IntentProposal(
                title="Move to Berlin",
                latent_goal="Relocate to Berlin",
                privacy_tier="local_only",
                status="active",
                confidence=0.4,
                supporting_event_ids=[],
                contradictory_event_ids=[str(ev_contra.id)],
                related_entities=["berlin"],
            )
        ]
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    reflector.run_cycle(now=t_contra + timedelta(hours=1))

    # Verify updated intent
    updated_intent = mem_store.get_intent_hypothesis(intent.id)
    assert updated_intent is not None
    # Confidence must have decreased monotonically from 0.8
    assert updated_intent.confidence < 0.8
    # Supporting evidence MUST NOT have been erased
    assert len(updated_intent.supporting_evidence) == 2
    assert any(e["event_id"] == old_ev_id1 for e in updated_intent.supporting_evidence)
    # Contradictory evidence MUST have the new event
    assert len(updated_intent.contradictory_evidence) == 1
    assert updated_intent.contradictory_evidence[0]["event_id"] == str(ev_contra.id)


def test_severe_contradiction_decays_confidence_to_floor_and_transitions_to_dormant(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (c2):

    When confidence drops below 0.25 after severe contradiction, status transitions
    to 'dormant' while confidence is bounded >= 0.05.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    intent = IntentHypothesis(
        title="Move to Berlin",
        latent_goal="Relocate to Berlin",
        privacy_tier="local_only",
        status="emerging",
        confidence=0.3,
        supporting_evidence=[{"event_id": str(uuid4()), "summary": "Search", "timestamp": "2026-11-01T10:00:00Z", "source": "browser_search"}],
        contradictory_evidence=[],
    )
    mem_store.upsert_intent_hypothesis(intent)

    ev_contra, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            timestamp=datetime.now(timezone.utc),
            title="Accepted 5-Year Role in Bangalore.pdf",
            content_text="Accepted non-transferable 5-year on-site engineering leadership role in Bangalore.",
            privacy_tier="local_only",
        )
    )

    mock_patch = ConsolidationPatch(
        intent_hypotheses=[
            IntentProposal(
                title="Move to Berlin",
                latent_goal="Relocate to Berlin",
                privacy_tier="local_only",
                status="emerging",
                confidence=0.01,  # LLM tries to set < 0.05
                contradictory_event_ids=[str(ev_contra.id)],
            )
        ]
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    reflector.run_cycle()

    updated = mem_store.get_intent_hypothesis(intent.id)
    assert updated is not None
    assert updated.confidence >= 0.05, "Confidence floor is 0.05"
    assert updated.status == "dormant", "Status should transition to dormant when confidence < 0.25"
    assert len(updated.supporting_evidence) == 1
    assert len(updated.contradictory_evidence) == 1


# ============================================================================
# Privacy-Tier Isolation & Ollama Offline Tests (Behavior D)
# ============================================================================


def test_ollama_offline_for_local_tier_leaves_local_only_unconsolidated_while_sanitized_cloud_completes(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (d):

    OllamaOfflineForLocalTierError leaves local_only events unconsolidated while
    completing sanitized_cloud / public batches normally.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    # Ingest 1 local_only event and 1 sanitized_cloud event
    ev_local, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            title="local_notes.txt",
            content_text="Local private notes",
            privacy_tier="local_only",
        )
    )
    ev_cloud, _ = mem_store.ingest_event(
        EventIn(
            source="browser_visit",
            event_type="page_view",
            title="Public Rust Documentation",
            content_text="Public documentation about async Rust",
            privacy_tier="sanitized_cloud",
        )
    )

    # Define side effect for complete_json: raise on local_only, succeed on sanitized_cloud
    def mock_complete_json(*args, **kwargs):
        tier = kwargs.get("privacy_tier")
        if tier == "local_only":
            raise OllamaOfflineForLocalTierError("Ollama daemon is offline at 127.0.0.1:11434")
        return ConsolidationPatch(
            memories=[
                MemoryProposal(
                    summary="User read public async Rust docs",
                    plane="learning",
                    privacy_tier="sanitized_cloud",
                    supporting_event_ids=[str(ev_cloud.id)],
                )
            ]
        )

    test_gateway.complete_json = MagicMock(side_effect=mock_complete_json)

    # Run reflection cycle
    report = reflector.run_cycle()

    # Assertions
    unconsolidated_local = mem_store.list_unconsolidated_events("local_only")
    assert len(unconsolidated_local) == 1
    assert unconsolidated_local[0].id == ev_local.id, "local_only event must remain unconsolidated"

    unconsolidated_cloud = mem_store.list_unconsolidated_events("sanitized_cloud")
    assert len(unconsolidated_cloud) == 0, "sanitized_cloud event must be consolidated"

    assert report["tiers"]["local_only"]["status"] == "deferred_ollama_offline"
    assert report["tiers"]["sanitized_cloud"]["status"] == "completed"


# ============================================================================
# Brief Compiler Tests (Behavior E)
# ============================================================================


def test_compile_all_writes_bounded_l0_and_l1_and_topic_dossiers(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore
):
    """Behavior (e):

    compile_all() writes L0_identity.md (bounded <= 600 estimated tokens),
    L1_active_state.md, and topic dossiers with sanitized filenames.
    """
    pime_dir = tmp_path / ".pime"
    compiler = BriefCompiler(pime_dir=pime_dir, store=mem_store, graph=mem_graph)

    # 1. Populate store with memories, confirmed intent, learning topics, open loops
    mem_store.insert_memory(
        MemoryRecord(
            plane="cognitive",
            privacy_tier="local_only",
            summary="User is a Senior Systems Engineer focusing on Rust, Python, and local AI",
            detail="Over 10 years experience building distributed backend architectures.",
        )
    )
    mem_store.insert_memory(
        MemoryRecord(
            plane="semantic",
            privacy_tier="local_only",
            summary="User prefers concise CLI tools over complex GUI wrappers",
        )
    )
    mem_store.upsert_intent_hypothesis(
        IntentHypothesis(
            title="Relocate to Germany",
            latent_goal="Apply for German freelance visa",
            privacy_tier="local_only",
            status="confirmed",
            confidence=0.95,
            supporting_evidence=[{"event_id": str(uuid4()), "summary": "Confirmed goal", "timestamp": "2026-11-01T10:00:00Z", "source": "ai_chat"}],
        )
    )
    mem_store.upsert_open_loop(
        OpenLoop(
            watch_type="web_search",
            sanitized_query_or_url="German freelance visa quota update 2027",
            status="active",
        )
    )
    mem_store.upsert_learning_topic(
        topic_slug="falkordb-cypher",
        concept_name="FalkorDB Cypher Queries",
        mastery_delta=0.7,
        demonstrated_signals=[{"signal": "Wrote bi-temporal invalidation queries"}],
        gaps=["Personalized PageRank dampening factor tuning"],
    )

    # 2. Compile
    paths = compiler.compile_all()

    l0_path = paths["l0"]
    l1_path = paths["l1"]
    assert l0_path.is_file()
    assert l1_path.is_file()

    # Verify L0 token bound (<= 600 est. tokens: len(text) // 4 <= 600)
    l0_text = l0_path.read_text(encoding="utf-8")
    est_tokens_l0 = len(l0_text) // 4
    assert est_tokens_l0 <= 600, f"L0 token estimate {est_tokens_l0} exceeds 600 limit"
    assert "Senior Systems Engineer" in l0_text
    assert "Relocate to Germany" in l0_text

    # Verify L1 clean section separation
    l1_text = l1_path.read_text(encoding="utf-8")
    assert "Confirmed Facts / Preferences" in l1_text
    assert "Active Hypotheses" in l1_text
    assert "Open Watch Loops" in l1_text
    assert "Learning Topics" in l1_text
    assert "German freelance visa quota update" in l1_text
    assert "FalkorDB Cypher Queries" in l1_text

    # Verify topic dossiers
    topic_dossier = pime_dir / "briefs" / "topics" / "falkordb-cypher.md"
    assert topic_dossier.is_file()
    dossier_text = topic_dossier.read_text(encoding="utf-8")
    assert "FalkorDB Cypher Queries" in dossier_text


def test_compile_all_respects_manual_override_in_procedural_skills(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore
):
    """Behavior (e2):

    compile_all() must NOT overwrite procedural skill files that have
    manual_override: true in their YAML frontmatter.
    """
    pime_dir = tmp_path / ".pime"
    skills_dir = pime_dir / "skills" / "procedural"
    skills_dir.mkdir(parents=True, exist_ok=True)

    # Pre-create a manually overridden skill file
    manual_skill_path = skills_dir / "coding-style.md"
    manual_content = """---
name: Coding Style
slug: coding-style
privacy_tier: local_only
manual_override: true
triggers:
  - python
  - rust
updated_at: 2026-11-01T00:00:00Z
---
# Coding Style
DO NOT TOUCH: Strictly prefer pure functions and immutable data structures.
"""
    manual_skill_path.write_text(manual_content, encoding="utf-8")

    compiler = BriefCompiler(pime_dir=pime_dir, store=mem_store, graph=mem_graph)

    # Compile with a proposed change to coding-style
    compiler.write_procedural_skill(
        name="Coding Style",
        slug="coding-style",
        privacy_tier="local_only",
        triggers=["python"],
        guidance="Automated procedural guidance that should be rejected due to manual override.",
    )

    # Assert content remained untouched
    current_content = manual_skill_path.read_text(encoding="utf-8")
    assert "DO NOT TOUCH" in current_content
    assert "Automated procedural guidance" not in current_content


def test_read_manual_skill_overrides_parses_frontmatter_and_content(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore
):
    """Behavior (e3):

    read_manual_skill_overrides() cleanly extracts YAML frontmatter and markdown body
    without external YAML library dependencies.
    """
    pime_dir = tmp_path / ".pime"
    skills_dir = pime_dir / "skills" / "procedural"
    skills_dir.mkdir(parents=True, exist_ok=True)

    skill_1 = skills_dir / "review-rules.md"
    skill_1.write_text("""---
name: Review Rules
slug: review-rules
privacy_tier: local_only
manual_override: true
triggers:
  - pr-review
  - code-review
updated_at: 2026-11-10T12:00:00Z
---
# Review Rules
1. Always check thread safety.
""", encoding="utf-8")

    skill_2 = skills_dir / "auto-generated.md"
    skill_2.write_text("""---
name: Auto Generated
slug: auto-generated
privacy_tier: local_only
manual_override: false
triggers:
  - generic
updated_at: 2026-11-10T12:00:00Z
---
# Auto Generated
Standard notes.
""", encoding="utf-8")

    compiler = BriefCompiler(pime_dir=pime_dir, store=mem_store, graph=mem_graph)
    overrides = compiler.read_manual_skill_overrides()

    assert len(overrides) == 1
    assert overrides[0]["slug"] == "review-rules"
    assert overrides[0]["manual_override"] is True
    assert "pr-review" in overrides[0]["triggers"]
    assert "Always check thread safety" in overrides[0]["body"]


# ============================================================================
# Intent Feedback Lifecycle Tests (Behavior F)
# ============================================================================


def test_apply_intent_feedback_lifecycle_actions(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (f):

    apply_intent_feedback handles confirm, reject, snooze, complete, and abandon,
    synchronizing linked open_loops.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    # Create intent
    intent = IntentHypothesis(
        title="Learn FalkorDB Graph Analytics",
        latent_goal="Master bi-temporal graph analytics",
        privacy_tier="local_only",
        status="emerging",
        confidence=0.5,
    )
    mem_store.upsert_intent_hypothesis(intent)

    # Link an open loop
    loop = OpenLoop(
        intent_id=intent.id,
        watch_type="web_search",
        sanitized_query_or_url="FalkorDB release notes 2027",
        status="active",
    )
    mem_store.upsert_open_loop(loop)

    # 1. Action: confirm
    confirmed = reflector.apply_intent_feedback(intent.id, action="confirm", note="User explicitly approved in HUD")
    assert confirmed.status == "confirmed"
    assert confirmed.confidence >= 0.9
    assert confirmed.user_feedback_note == "User explicitly approved in HUD"

    # 2. Action: snooze
    t_now = datetime(2026, 11, 14, 10, 0, tzinfo=timezone.utc)
    snoozed = reflector.apply_intent_feedback(intent.id, action="snooze", note="Check next month", now=t_now)
    assert snoozed.status == "dormant"
    assert snoozed.reassessment_date == t_now + timedelta(days=30)
    # Linked loops should have next_check_at updated to now + 30d
    loops = mem_store.list_open_loops()
    matching_loop = [l for l in loops if l.id == loop.id][0]
    assert matching_loop.next_check_at >= t_now + timedelta(days=29)

    # 3. Action: reject
    rejected = reflector.apply_intent_feedback(intent.id, action="reject", note="Not interested")
    assert rejected.status == "rejected"
    loops = mem_store.list_open_loops()
    matching_loop = [l for l in loops if l.id == loop.id][0]
    assert matching_loop.status == "cancelled"

    # 4. Action: complete
    intent2 = mem_store.upsert_intent_hypothesis(
        IntentHypothesis(
            title="Complete Rust Course",
            latent_goal="Finish async course",
            status="active",
        )
    )
    loop2 = mem_store.upsert_open_loop(
        OpenLoop(
            intent_id=intent2.id,
            watch_type="web_search",
            sanitized_query_or_url="Rust course exercises",
            status="active",
        )
    )
    completed = reflector.apply_intent_feedback(intent2.id, action="complete")
    assert completed.status == "completed"
    loops2 = mem_store.list_open_loops()
    m2 = [l for l in loops2 if l.id == loop2.id][0]
    assert m2.status == "completed"

    # 5. Action: abandon cancels linked open loops
    intent3 = mem_store.upsert_intent_hypothesis(
        IntentHypothesis(
            title="Abandoned Research",
            latent_goal="Some old idea",
            status="active",
        )
    )
    loop3 = mem_store.upsert_open_loop(
        OpenLoop(
            intent_id=intent3.id,
            watch_type="web_search",
            sanitized_query_or_url="Old idea updates",
            status="active",
        )
    )
    abandoned = reflector.apply_intent_feedback(intent3.id, action="abandon")
    assert abandoned.status == "abandoned"
    loops3 = mem_store.list_open_loops()
    m3 = [l for l in loops3 if l.id == loop3.id][0]
    assert m3.status == "cancelled"


def test_apply_intent_feedback_unknown_action_or_id_raises(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Behavior (f2): Unknown action or nonexistent intent ID raises ValueError."""
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    with pytest.raises(ValueError, match="not found"):
        reflector.apply_intent_feedback(uuid4(), action="confirm")

    intent = mem_store.upsert_intent_hypothesis(
        IntentHypothesis(title="Sample Goal", latent_goal="Goal")
    )
    with pytest.raises(ValueError, match="Unknown action"):
        reflector.apply_intent_feedback(intent.id, action="invalid_action")


# ============================================================================
# Centralized Store CRUD Tests (Task 5 database additions)
# ============================================================================


def test_store_crud_memories_intents_loops_topics(mem_store: PostgresMemoryStore):
    """Verifies that all Task 5 domain CRUD methods function cleanly on PostgresMemoryStore."""
    # 1. Memories CRUD with provenance evidence
    t0 = datetime.now(timezone.utc)
    ev, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            title="resume.md",
            content_text="Experienced with Kubernetes and Postgres",
            privacy_tier="local_only",
        )
    )

    mem1 = MemoryRecord(
        plane="semantic",
        privacy_tier="local_only",
        summary="User has deep Kubernetes experience",
        detail="Managed 50-node clusters",
        confidence=0.9,
    )
    saved_mem1 = mem_store.insert_memory(mem1, evidence_event_ids=[ev.id])
    assert saved_mem1.id == mem1.id

    # Supersede memory
    mem2 = MemoryRecord(
        plane="semantic",
        privacy_tier="local_only",
        summary="User is a Kubernetes cluster architect",
        confidence=0.95,
    )
    saved_mem2 = mem_store.supersede_memory(old_memory_id=mem1.id, new_memory=mem2, evidence_event_ids=[ev.id])
    assert saved_mem2.id == mem2.id

    # List memories
    active_mems = mem_store.list_memories(max_privacy_tier="local_only", status="active")
    assert any(m.id == mem2.id for m in active_mems)
    assert not any(m.id == mem1.id for m in active_mems)

    outdated_mems = mem_store.list_memories(max_privacy_tier="local_only", status="outdated")
    old_m = [m for m in outdated_mems if m.id == mem1.id][0]
    assert old_m.superseded_by == mem2.id

    # 2. Intent Hypotheses CRUD
    intent = IntentHypothesis(
        title="Learn Zig Programming",
        latent_goal="Build embedded tooling in Zig",
        privacy_tier="sanitized_cloud",
        status="emerging",
        confidence=0.6,
    )
    saved_intent = mem_store.upsert_intent_hypothesis(intent)
    assert saved_intent.title == "Learn Zig Programming"

    found = mem_store.find_intent_by_title("learn zig programming")
    assert found is not None
    assert found.id == intent.id

    by_id = mem_store.get_intent_hypothesis(intent.id)
    assert by_id is not None
    assert by_id.title == intent.title

    # Privacy tier filter check
    public_intents = mem_store.list_intent_hypotheses(max_privacy_tier="public")
    assert not any(i.id == intent.id for i in public_intents)
    cloud_intents = mem_store.list_intent_hypotheses(max_privacy_tier="sanitized_cloud")
    assert any(i.id == intent.id for i in cloud_intents)

    # 3. Open Loops CRUD
    loop = OpenLoop(
        intent_id=intent.id,
        watch_type="web_search",
        sanitized_query_or_url="Zig 0.14 release notes",
        status="active",
    )
    saved_loop = mem_store.upsert_open_loop(loop)
    assert saved_loop.id == loop.id

    open_loops = mem_store.list_open_loops(status="active")
    assert any(l.id == loop.id for l in open_loops)

    # Cancel open loops for intent
    updated_cnt = mem_store.cancel_or_snooze_loops_for_intent(intent.id, status="cancelled")
    assert updated_cnt == 1
    cancelled_loops = mem_store.list_open_loops(status="cancelled")
    assert any(l.id == loop.id for l in cancelled_loops)

    # 4. Learning Topics CRUD
    topic = mem_store.upsert_learning_topic(
        topic_slug="zig-comptime",
        concept_name="Zig Comptime Metaprogramming",
        mastery_delta=0.4,
        demonstrated_signals=[{"signal": "Wrote generic hash table"}],
        gaps=["Inline assembly"],
    )
    assert topic["topic_slug"] == "zig-comptime"
    assert topic["mastery_estimate"] == 0.4
    assert len(topic["demonstrated_signals"]) == 1

    # Incremental update
    updated_topic = mem_store.upsert_learning_topic(
        topic_slug="zig-comptime",
        concept_name="Zig Comptime Metaprogramming",
        mastery_delta=0.3,
        demonstrated_signals=[{"signal": "Implemented custom allocator"}],
        gaps=["Type function memoization"],
    )
    assert updated_topic["mastery_estimate"] == pytest.approx(0.7)
    assert len(updated_topic["demonstrated_signals"]) == 2

    topic_list = mem_store.list_learning_topics(limit=10)
    assert any(t["topic_slug"] == "zig-comptime" for t in topic_list)


# ============================================================================
# Live Integration Test (Skipped if loopback :5433 or :6380 unconnectable)
# ============================================================================


@pytest.mark.skipif(
    not is_service_connectable("127.0.0.1", 5433) or not is_service_connectable("127.0.0.1", 6380),
    reason="Live PostgreSQL (:5433) or FalkorDB (:6380) is not connectable in this environment",
)
def test_live_postgres_and_falkordb_reflection_cycle(tmp_path: Path):
    """Executes genuine SQL against PostgreSQL and genuine Cypher against FalkorDB."""
    config = load_config(tmp_path)
    store = PostgresMemoryStore(config=config)
    store.ensure_schema()

    graph = BiTemporalGraphStore(config=config)
    gateway = ModelGateway(config=config, test_mode=True)
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=store, graph=graph)
    reflector = System2Reflector(config=config, store=store, graph=graph, gateway=gateway, brief_compiler=compiler)

    prefix = f"live_{uuid4().hex[:6]}"
    store.upsert_source_permission(f"{prefix}_search", allowed=True, default_privacy_tier="local_only")

    # Ingest 3 events
    t0 = datetime.now(timezone.utc)
    for i in range(3):
        store.ingest_event(
            EventIn(
                source=f"{prefix}_search",
                event_type="query",
                timestamp=t0 + timedelta(hours=i),
                title=f"{prefix} test search {i}",
                content_text="Live verification search query",
                raw_payload={"session_id": f"sess_{i}"},
                privacy_tier="local_only",
            )
        )

    # Mock gateway completion
    mock_patch = ConsolidationPatch(
        memories=[
            MemoryProposal(
                summary=f"Live memory {prefix}",
                plane="semantic",
                privacy_tier="local_only",
            )
        ],
        intent_hypotheses=[
            IntentProposal(
                title=f"Live Intent {prefix}",
                latent_goal="Test live database persistence",
                privacy_tier="local_only",
                status="active",
                confidence=0.75,
            )
        ],
    )
    gateway.complete_json = MagicMock(return_value=mock_patch)

    report = reflector.run_cycle(now=t0 + timedelta(hours=4))
    assert report["processed_events"] >= 3

    intents = store.list_intent_hypotheses(max_privacy_tier="local_only")
    matching = [i for i in intents if i.title == f"Live Intent {prefix}"]
    assert len(matching) == 1
    assert matching[0].status == "emerging"


# ============================================================================
# Regression Tests for Review Round 1 Findings (Findings 1 - 5)
# ============================================================================


def test_embed_precomputation_aborts_local_tier_before_any_db_mutations(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Regression Test 1 (Finding 1 [Critical]):

    Precomputing embeddings ensures that if Ollama raises OllamaOfflineForLocalTierError
    on proposal #2, 0 memories are written to the database and all events stay unconsolidated.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    ev1, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            title="file1.txt",
            content_text="Local text 1",
            privacy_tier="local_only",
        )
    )
    ev2, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            title="file2.txt",
            content_text="Local text 2",
            privacy_tier="local_only",
        )
    )

    mock_patch = ConsolidationPatch(
        memories=[
            MemoryProposal(
                summary="Memory 1 summary",
                plane="semantic",
                privacy_tier="local_only",
                supporting_event_ids=[str(ev1.id)],
            ),
            MemoryProposal(
                summary="Memory 2 summary",
                plane="semantic",
                privacy_tier="local_only",
                supporting_event_ids=[str(ev2.id)],
            ),
        ]
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    call_count = 0

    def mock_embed(text: str):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OllamaOfflineForLocalTierError("Ollama offline on call 2")
        return [0.1] * 768

    test_gateway.embed = MagicMock(side_effect=mock_embed)

    report = reflector.run_cycle()

    # Assert: 0 memories were written to store!
    mems = mem_store.list_memories(max_privacy_tier="local_only")
    assert len(mems) == 0, f"Expected 0 memories written, got {len(mems)}"

    # Assert: All events remain unconsolidated!
    unconsolidated = mem_store.list_unconsolidated_events("local_only")
    assert len(unconsolidated) == 2, "Events must remain unconsolidated"
    assert report["tiers"]["local_only"]["status"] == "deferred_ollama_offline"


def test_hallucinated_and_non_uuid_supporting_eids_filtered(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Regression Test 2 (Finding 2 [Important]):

    Hallucinated or non-UUID supporting event IDs are deterministically filtered
    so that only genuine batch event IDs are linked into memory_evidence.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    real_ev, _ = mem_store.ingest_event(
        EventIn(
            source="laptop_file",
            event_type="file_save",
            title="real_notes.txt",
            content_text="Real notes content",
            privacy_tier="local_only",
        )
    )

    hallucinated_uuid = str(uuid4())
    mock_patch = ConsolidationPatch(
        memories=[
            MemoryProposal(
                summary="Filtered provenance memory",
                plane="semantic",
                privacy_tier="local_only",
                supporting_event_ids=["not-a-uuid-at-all", hallucinated_uuid, str(real_ev.id)],
            )
        ]
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    report = reflector.run_cycle()
    assert report["tiers"]["local_only"]["status"] == "completed"

    mems = mem_store.list_memories(max_privacy_tier="local_only")
    assert len(mems) == 1

    # Verify memory_evidence table in mem_store contains only the real event
    with mem_store.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT event_id FROM memory_evidence WHERE memory_id = %s;", (str(mems[0].id),))
            ev_rows = cur.fetchall()
            ev_ids = [str(r[0]) for r in ev_rows]
            assert str(real_ev.id) in ev_ids
            assert hallucinated_uuid not in ev_ids
            assert "not-a-uuid-at-all" not in ev_ids


def test_local_only_batch_clamps_llm_proposed_public_tier(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Regression Test 3 (Finding 3 [Important]):

    A local_only batch strictly clamps LLM-proposed 'public' privacy tiers on
    memories, intent hypotheses, graph nodes, and edges to 'local_only'.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    base_t = datetime.now(timezone.utc)
    evs = []
    for i in range(3):
        ev, _ = mem_store.ingest_event(
            EventIn(
                source="browser_search",
                event_type="query",
                timestamp=base_t + timedelta(hours=i),
                title=f"Search session {i}",
                content_text="Query text",
                raw_payload={"session_id": f"sess-{i}"},
                privacy_tier="local_only",
            )
        )
        evs.append(ev)

    mock_patch = ConsolidationPatch(
        memories=[
            MemoryProposal(
                summary="Attempted public memory",
                plane="semantic",
                privacy_tier="public",  # LLM tries to downgrade privacy
                supporting_event_ids=[str(evs[0].id)],
            )
        ],
        intent_hypotheses=[
            IntentProposal(
                title="Attempted Public Intent",
                latent_goal="Intent goal",
                privacy_tier="public",  # LLM tries to downgrade privacy
                status="emerging",
                confidence=0.7,
                supporting_event_ids=[str(e.id) for e in evs],
            )
        ],
        graph_nodes=[
            GraphNodeProposal(
                slug="public-node",
                name="Public Node",
                privacy_tier="public",  # LLM tries to downgrade privacy
            )
        ],
        graph_edges=[
            GraphEdgeProposal(
                src_slug="public-node",
                rel_type="RELATED_TO",
                dst_slug="public-node",
                privacy_tier="public",  # LLM tries to downgrade privacy
            )
        ],
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    reflector.run_cycle()

    # 1. Memory must be clamped to local_only
    mems = mem_store.list_memories(max_privacy_tier="local_only")
    target_mem = [m for m in mems if m.summary == "Attempted public memory"][0]
    assert target_mem.privacy_tier == "local_only"

    # 2. Intent must be clamped to local_only
    intent = mem_store.find_intent_by_title("Attempted Public Intent")
    assert intent is not None
    assert intent.privacy_tier == "local_only"

    # 3. Graph node must be clamped to local_only
    node = mem_graph.get_node("public-node")
    assert node is not None
    assert node["privacy_tier"] == "local_only"

    # 4. Graph edge must be clamped to local_only
    edges = mem_graph.get_edges("public-node", "RELATED_TO", include_invalid=True)
    assert len(edges) == 1
    assert edges[0]["privacy_tier"] == "local_only"


def test_open_loop_dropped_when_linked_intent_dropped_by_heuristic_gate(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Regression Test 4 (Finding 4 [Important]):

    If an open loop references an intent_title for an intent dropped by the heuristic gate,
    it must NOT be created as an orphaned open loop.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    # 1 single stray search event (fails >= 3 session gate)
    ev, _ = mem_store.ingest_event(
        EventIn(
            source="browser_search",
            event_type="query",
            title="Move to Canada express entry requirements",
            content_text="Canada immigration search",
            raw_payload={"session_id": "single-sess"},
            privacy_tier="local_only",
        )
    )

    mock_patch = ConsolidationPatch(
        intent_hypotheses=[
            IntentProposal(
                title="Move to Canada",
                latent_goal="Immigrate to Canada via Express Entry",
                privacy_tier="local_only",
                status="active",
                confidence=0.8,
                supporting_event_ids=[str(ev.id)],
            )
        ],
        open_loops=[
            OpenLoopProposal(
                intent_title="Move to Canada",
                sanitized_query_or_url="https://canada.ca/express-entry-draws",
                watch_type="page_diff",
            )
        ],
    )
    test_gateway.complete_json = MagicMock(return_value=mock_patch)

    reflector.run_cycle()

    # Assert: 0 intents and 0 open loops created!
    intents = mem_store.list_intent_hypotheses()
    assert len(intents) == 0, "Intent should be dropped by heuristic gate"

    loops = mem_store.list_open_loops()
    assert len(loops) == 0, "Open loop for dropped intent must NOT be created"


def test_l0_boundary_length_strict_token_bound(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore
):
    """Regression Test 5 (Finding 5 [Important]):

    Boundary test for L0 compilation ensuring that even near the ~2345 char threshold,
    len(l0) <= 2400 chars and len(l0) // 4 <= 600 estimated tokens unconditionally.
    """
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)

    # Insert multiple large memories pushing content right to ~2345 chars
    for i in range(15):
        chunk = f"Key confirmed preference #{i}: " + ("x" * 150)
        mem_store.insert_memory(
            MemoryRecord(
                plane="cognitive",
                privacy_tier="local_only",
                summary=chunk,
            )
        )

    paths = compiler.compile_all()
    l0_path = paths["l0"]
    l0_text = l0_path.read_text(encoding="utf-8")

    assert len(l0_text) <= 2400, f"Expected len <= 2400, got {len(l0_text)}"
    est_tokens = len(l0_text) // 4
    assert est_tokens <= 600, f"Expected est_tokens <= 600, got {est_tokens}"


def test_real_llm_enum_coercion_and_graph_identifier_sanitization(
    tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore, test_gateway: ModelGateway
):
    """Real local LLMs sometimes emit source names for plane or spaced graph labels/rel_types."""
    compiler = BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)
    reflector = System2Reflector(
        config=load_config(tmp_path),
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )

    ev, _ = mem_store.ingest_event(
        EventIn(
            source="ai_chat",
            event_type="prompt",
            title="HNSW Tuning",
            content_text="Configure pgvector HNSW tuning with ef_search 64.",
            privacy_tier="local_only",
        )
    )

    # Simulate raw JSON validation of real LLM drift
    patch = ConsolidationPatch.model_validate(
        {
            "memories": [
                {
                    "summary": "pgvector HNSW uses ef_search 64",
                    "detail": "Tuned local index.",
                    "plane": "clipagent_notes",
                    "privacy_tier": "invalid_tier",
                    "supporting_event_ids": [str(ev.id)],
                }
            ],
            "graph_nodes": [
                {
                    "label": "pgvector HNSW Tuning",
                    "slug": "  HNSW Index ",
                    "name": "HNSW Index",
                }
            ],
            "graph_edges": [
                {
                    "src_slug": "hnsw_index",
                    "rel_type": "uses param!",
                    "dst_slug": "ef search",
                    "source_event_id": str(ev.id),
                }
            ],
            "learning_topics": [
                {"topic": "pgvector HNSW tuning", "proposal": True},
            ],
            "open_loops": None,
            "procedural_skills": None,
        }
    )
    assert patch.memories[0].plane == "semantic"
    assert patch.memories[0].privacy_tier == "local_only"
    assert patch.learning_topics[0].topic_slug == "pgvector_hnsw_tuning"
    assert patch.learning_topics[0].concept_name == "pgvector HNSW tuning"
    assert patch.open_loops == []
    assert patch.procedural_skills == []

    test_gateway.complete_json = MagicMock(return_value=patch)
    result = reflector.run_cycle()
    assert result["processed_events"] == 1
    assert result["tiers"]["local_only"]["status"] == "completed"

    mems = mem_store.list_memories(max_privacy_tier="local_only", status="active", plane="semantic")
    assert any(m.summary == "pgvector HNSW uses ef_search 64" and m.plane == "semantic" for m in mems)

    node = mem_graph.get_node("hnsw_index")
    assert node is not None
    assert node["label"] == "pgvector_HNSW_Tuning"
    dst_node = mem_graph.get_node("ef_search")
    assert dst_node is not None
