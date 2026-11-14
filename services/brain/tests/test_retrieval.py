"""Tests for Deterministic 4-Way Hybrid Retrieval & /v1/ask."""

from datetime import datetime, timezone
from pathlib import Path
import socket
from unittest.mock import MagicMock
from uuid import uuid4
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
    IntentHypothesis,
    MemoryRecord,
    RetrieveRequest,
    RetrieveResponse,
    WorldClaim,
)
from pime_brain.briefs import BriefCompiler
from pime_brain.retrieval import HybridRetriever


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
    return store


@pytest.fixture
def mem_graph() -> BiTemporalGraphStore:
    g = create_in_memory_graph("test_retrieval_graph")
    return BiTemporalGraphStore(graph=g)


@pytest.fixture
def test_gateway(tmp_path: Path) -> ModelGateway:
    cfg = load_config(tmp_path)
    return ModelGateway(config=cfg, test_mode=True)


@pytest.fixture
def compiler(tmp_path: Path, mem_store: PostgresMemoryStore, mem_graph: BiTemporalGraphStore) -> BriefCompiler:
    return BriefCompiler(pime_dir=tmp_path / ".pime", store=mem_store, graph=mem_graph)


@pytest.fixture
def retriever(
    tmp_path: Path,
    mem_store: PostgresMemoryStore,
    mem_graph: BiTemporalGraphStore,
    test_gateway: ModelGateway,
    compiler: BriefCompiler,
) -> HybridRetriever:
    cfg = load_config(tmp_path)
    return HybridRetriever(
        config=cfg,
        store=mem_store,
        graph=mem_graph,
        gateway=test_gateway,
        brief_compiler=compiler,
    )


# ============================================================================
# Core Retrieval Tests
# ============================================================================


def test_retrieve_makes_zero_llm_completion_calls(
    retriever: HybridRetriever,
    test_gateway: ModelGateway,
):
    """Requirement (a): retrieve() MUST make strictly 0 calls to complete_text or complete_json."""
    mock_complete_text = MagicMock(side_effect=RuntimeError("complete_text called in zero-LLM path"))
    mock_complete_json = MagicMock(side_effect=RuntimeError("complete_json called in zero-LLM path"))
    test_gateway.complete_text = mock_complete_text  # type: ignore[method-assign]
    test_gateway.complete_json = mock_complete_json  # type: ignore[method-assign]

    req = RetrieveRequest(query="python backend architecture", max_privacy_tier="local_only")
    resp = retriever.retrieve(req)

    assert isinstance(resp, RetrieveResponse)
    assert mock_complete_text.call_count == 0
    assert mock_complete_json.call_count == 0


def test_rrf_fusion_elevates_multi_branch_matches(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    mem_graph: BiTemporalGraphStore,
    test_gateway: ModelGateway,
):
    """Requirement (b): RRF cleanly elevates items matching both vector semantics + graph hops + keyword BM25."""
    q_text = "python distributed systems architect"
    q_emb = test_gateway.embed(q_text)

    # Item A: matches vector (high similarity), keyword BM25 ("python distributed systems"), and graph seed/hops
    mem_a = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="Expert in python distributed systems architecting cloud backends",
        detail="Deep experience with Python, Kafka, and microservices.",
        status="active",
        embedding=q_emb,
    )
    mem_store.insert_memory(mem_a)

    # Item B: matches only vector semantics (same embedding, but different generic text without exact keywords)
    mem_b = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="Designs robust networked software clusters and backend concurrency",
        detail="Experienced in scalable cloud deployments.",
        status="active",
        embedding=q_emb,
    )
    mem_store.insert_memory(mem_b)

    # Item C: matches only keyword FTS (different orthogonal embedding)
    other_emb = test_gateway.embed("completely unrelated medical dermatology topic")
    mem_c = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="Distributed systems maintenance log",
        detail="Notes on server cluster maintenance.",
        status="active",
        embedding=other_emb,
    )
    mem_store.insert_memory(mem_c)

    # Setup graph nodes & edge for Item A
    mem_graph.upsert_node("Skill", "python", "Python", privacy_tier="local_only")
    mem_graph.upsert_node("Role", "architect", "Systems Architect", privacy_tier="local_only")
    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    mem_graph.assert_edge(
        "python",
        "USED_BY",
        "architect",
        valid_at=t0,
        source_event_id="evt-1",
        confidence=1.0,
        privacy_tier="local_only",
    )

    req = RetrieveRequest(query=q_text, max_privacy_tier="local_only", top_k=5)
    resp = retriever.retrieve(req)

    assert len(resp.confirmed_facts) >= 2
    # Item A should be ranked #1 by RRF because it matched vector + FTS + graph
    assert resp.confirmed_facts[0] == mem_a.summary


def test_privacy_tier_isolation_on_briefs_facts_hypotheses_and_skills(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    compiler: BriefCompiler,
):
    """Requirement (c): max_privacy_tier='sanitized_cloud' strictly excludes local_only facts, hypotheses, and skills.

    Also tests that disk L0/L1 are NEVER returned for sanitized_cloud/public callers.
    """
    # 1. Insert local_only secret memory and intent
    secret_mem = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="Confidential annual salary is 250k USD",
        detail="Private financial contract details",
        status="active",
    )
    cloud_mem = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="sanitized_cloud",
        summary="Senior Python developer with 10 years experience",
        detail="Public work experience",
        status="active",
    )
    mem_store.insert_memory(secret_mem)
    mem_store.insert_memory(cloud_mem)

    secret_intent = IntentHypothesis(
        id=uuid4(),
        title="Secret Startup Acquisition",
        latent_goal="Sell current stealth project to BigTech",
        privacy_tier="local_only",
        status="active",
        confidence=0.85,
    )
    cloud_intent = IntentHypothesis(
        id=uuid4(),
        title="Learn Rust async networking",
        latent_goal="Master Tokio and async Rust ecosystem",
        privacy_tier="sanitized_cloud",
        status="active",
        confidence=0.75,
    )
    mem_store.upsert_intent_hypothesis(secret_intent)
    mem_store.upsert_intent_hypothesis(cloud_intent)

    # 2. Procedural skills: one local_only, one public
    compiler.write_procedural_skill(
        name="Private Financial Habit",
        slug="private-finance",
        privacy_tier="local_only",
        triggers=["salary", "finance", "money"],
        guidance="Never disclose local salary to cloud agents.",
    )
    compiler.write_procedural_skill(
        name="Python Code Style",
        slug="python-style",
        privacy_tier="public",
        triggers=["python", "coding", "style"],
        guidance="Use strict PEP 8 and type hints.",
    )

    # 3. Pre-compile L0 and L1 to disk with local_only content
    compiler.compile_all()
    disk_l0 = (compiler.briefs_dir / "L0_identity.md").read_text(encoding="utf-8")
    assert "250k USD" in disk_l0 or "Confidential" in disk_l0 or "Secret Startup" in disk_l0 or "Private" in disk_l0

    # 4. Retrieve with sanitized_cloud
    req = RetrieveRequest(query="salary and python coding style or rust networking", max_privacy_tier="sanitized_cloud")
    resp = retriever.retrieve(req)

    # Zero local_only leakage into briefs
    assert "250k USD" not in resp.l0_brief
    assert "Secret Startup" not in resp.l0_brief
    assert "250k USD" not in resp.l1_brief
    assert "Secret Startup" not in resp.l1_brief

    # Zero local_only leakage into confirmed_facts
    for fact in resp.confirmed_facts:
        assert "250k USD" not in fact
        assert "Confidential" not in fact

    # Zero local_only leakage into active_hypotheses
    hypothesis_titles = [h["title"] for h in resp.active_hypotheses]
    assert "Secret Startup Acquisition" not in hypothesis_titles
    assert any(h["title"] == "Learn Rust async networking" for h in resp.active_hypotheses)

    # Zero local_only leakage into procedural_skills
    skill_slugs = [s["slug"] for s in resp.procedural_skills]
    assert "private-finance" not in skill_slugs
    assert "python-style" in skill_slugs

    # Now verify local_only caller receives local_only context
    local_req = RetrieveRequest(query="salary and python coding style or rust networking", max_privacy_tier="local_only")
    local_resp = retriever.retrieve(local_req)
    local_skill_slugs = [s["slug"] for s in local_resp.procedural_skills]
    assert "private-finance" in local_skill_slugs


def test_fact_vs_hypothesis_separation(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
):
    """Requirement (d): Output keeps Confirmed Facts cleanly separate from Active Hypotheses."""
    confirmed_mem = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="User is currently based in Vancouver",
        status="active",
        confidence=1.0,
    )
    mem_store.insert_memory(confirmed_mem)

    unconfirmed_intent = IntentHypothesis(
        id=uuid4(),
        title="Relocate to Zurich in 2026",
        latent_goal="Pursue European tech opportunities",
        privacy_tier="local_only",
        status="emerging",
        confidence=0.45,
        supporting_evidence=[{"source": "browser_search", "query": "zurich tech visas"}],
        contradictory_evidence=[],
    )
    mem_store.upsert_intent_hypothesis(unconfirmed_intent)

    req = RetrieveRequest(query="Where does user live and relocate?", max_privacy_tier="local_only")
    resp = retriever.retrieve(req)

    # Confirmed facts contains Vancouver, but NOT Zurich hypothesis
    assert any("Vancouver" in f for f in resp.confirmed_facts)
    assert not any("Zurich" in f for f in resp.confirmed_facts)

    # Active hypotheses contains the unconfirmed hypothesis with confidence & evidence
    hyp = next(h for h in resp.active_hypotheses if h["title"] == "Relocate to Zurich in 2026")
    assert hyp["status"] == "emerging"
    assert hyp["confidence"] == 0.45
    assert len(hyp["supporting_evidence"]) == 1
    assert hyp["latent_goal"] == "Pursue European tech opportunities"


def test_retrieve_fails_closed_on_invalid_privacy_tier(retriever: HybridRetriever):
    """Validate req.max_privacy_tier in ('local_only', 'sanitized_cloud', 'public') fails closed."""
    with pytest.raises((ValueError, Exception)):
        # Construct RetrieveRequest with invalid privacy tier bypassing pydantic check if needed
        req = RetrieveRequest.model_construct(
            query="test",
            max_privacy_tier="unauthorized_tier",  # type: ignore[arg-type]
        )
        retriever.retrieve(req)


def test_retrieve_graceful_degradation_when_ollama_offline(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    test_gateway: ModelGateway,
):
    """When Ollama embedding service is unreachable, retrieval degrades gracefully to FTS+Graph without failing."""
    mock_embed = MagicMock(side_effect=OllamaOfflineForLocalTierError("Ollama offline"))
    test_gateway.embed = mock_embed  # type: ignore[method-assign]

    mem = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="PostgreSQL database administration and query optimization",
        status="active",
    )
    mem_store.insert_memory(mem)

    req = RetrieveRequest(query="PostgreSQL administration", max_privacy_tier="local_only")
    # Must NOT raise OllamaOfflineForLocalTierError; must complete retrieval via FTS
    resp = retriever.retrieve(req)

    assert isinstance(resp, RetrieveResponse)
    assert any("PostgreSQL" in f for f in resp.confirmed_facts)


def test_retrieve_respects_top_k_budget(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    test_gateway: ModelGateway,
):
    """Retrieval cleanly clamps returned facts to top_k budget."""
    emb = test_gateway.embed("budget test")
    for i in range(15):
        mem = MemoryRecord(
            id=uuid4(),
            plane="semantic",
            privacy_tier="local_only",
            summary=f"Factual statement number {i} regarding budget",
            status="active",
            embedding=emb,
        )
        mem_store.insert_memory(mem)

    req = RetrieveRequest(query="budget statement", top_k=5, max_privacy_tier="local_only")
    resp = retriever.retrieve(req)

    assert len(resp.confirmed_facts) <= 5


def test_ask_endpoint_synthesizes_grounded_answer(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    test_gateway: ModelGateway,
):
    """HybridRetriever.ask() builds a grounded prompt, calls complete_text, and returns structured result."""
    mem = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="User's primary programming languages are Python and Swift",
        status="active",
    )
    mem_store.insert_memory(mem)

    mock_complete = MagicMock(return_value="Based on your memory, your primary languages are Python and Swift.")
    test_gateway.complete_text = mock_complete  # type: ignore[method-assign]

    result = retriever.ask("What programming languages do I use?", max_privacy_tier="local_only")

    assert isinstance(result, dict)
    assert result["query"] == "What programming languages do I use?"
    assert "Python and Swift" in result["answer"]
    assert "context" in result
    assert mock_complete.call_count == 1
    # Verify grounded prompt contained confirmed facts
    call_prompt = mock_complete.call_args.kwargs.get("prompt") or (
        mock_complete.call_args.args[0] if mock_complete.call_args.args else ""
    )
    assert "Python and Swift" in call_prompt


def test_db_search_methods_and_world_claims(
    mem_store: PostgresMemoryStore,
    test_gateway: ModelGateway,
):
    """Direct verification of search_memories_vector, search_memories_fts, insert_world_claim, search_world_claims."""
    v1 = test_gateway.embed("machine learning neural networks")
    v2 = test_gateway.embed("culinary baking sourdough bread")

    m1 = MemoryRecord(
        id=uuid4(),
        plane="learning",
        privacy_tier="sanitized_cloud",
        summary="Deep neural networks and transformer architecture",
        detail="Attention is all you need paper review",
        status="active",
        embedding=v1,
    )
    m2 = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="Sourdough bread starter maintenance and baking schedule",
        status="active",
        embedding=v2,
    )
    mem_store.insert_memory(m1)
    mem_store.insert_memory(m2)

    # 1. search_memories_vector
    vec_results = mem_store.search_memories_vector(v1, max_privacy_tier="sanitized_cloud", limit=5)
    assert len(vec_results) == 1
    assert vec_results[0][0].summary == m1.summary
    assert isinstance(vec_results[0][1], float)

    # 2. search_memories_fts
    fts_results = mem_store.search_memories_fts("neural transformer", max_privacy_tier="sanitized_cloud", limit=5)
    assert len(fts_results) >= 1
    assert fts_results[0][0].summary == m1.summary

    # Sourdough is local_only, must not be found when max_privacy_tier="sanitized_cloud"
    fts_priv = mem_store.search_memories_fts("sourdough", max_privacy_tier="sanitized_cloud", limit=5)
    assert len(fts_priv) == 0

    # 3. insert_world_claim & search_world_claims
    claim_emb = test_gateway.embed("German EU Blue Card minimum salary 2026")
    claim = WorldClaim(
        id=uuid4(),
        claim_text="German EU Blue Card minimum salary threshold for shortage occupations is 41041 EUR",
        verification_status="verified",
        confidence=0.95,
        source_url="https://make-it-in-germany.com/en/visa-residence/types/eu-blue-card",
        embedding=claim_emb,
    )
    mem_store.insert_world_claim(claim, evidence_text="Official immigration portal update")

    found_claims = mem_store.search_world_claims("German Blue Card salary", query_embedding=claim_emb, limit=5)
    assert len(found_claims) >= 1
    assert found_claims[0].claim_text == claim.claim_text


def test_as_of_temporal_filtering_across_memories_intents_graph_and_claims(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    mem_graph: BiTemporalGraphStore,
    test_gateway: ModelGateway,
):
    """Verifies as_of point-in-time temporal filtering across memories, intents, claims, and graph edges."""
    t_early = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
    t_mid = datetime(2024, 6, 1, 12, 0, tzinfo=timezone.utc)
    t_late = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)

    emb_early = test_gateway.embed("User lives in Seattle Washington")
    emb_late = test_gateway.embed("User relocated to Amsterdam Netherlands")

    # 1. Memories
    m_early = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="User lives in Seattle Washington",
        first_seen_at=t_early,
        last_seen_at=t_early,
        embedding=emb_early,
    )
    m_late = MemoryRecord(
        id=uuid4(),
        plane="semantic",
        privacy_tier="local_only",
        summary="User relocated to Amsterdam Netherlands",
        first_seen_at=t_late,
        last_seen_at=t_late,
        embedding=emb_late,
    )
    mem_store.insert_memory(m_early)
    mem_store.insert_memory(m_late)

    # 2. Intent Hypotheses
    i_early = IntentHypothesis(
        id=uuid4(),
        title="Learn Golang concurrency",
        latent_goal="Master Goroutines and Channels",
        privacy_tier="local_only",
        first_observed_at=t_early,
        last_observed_at=t_early,
        confidence=0.8,
    )
    i_late = IntentHypothesis(
        id=uuid4(),
        title="Learn Rust Tokio async",
        latent_goal="Master async Rust ecosystem",
        privacy_tier="local_only",
        first_observed_at=t_late,
        last_observed_at=t_late,
        confidence=0.8,
    )
    mem_store.upsert_intent_hypothesis(i_early)
    mem_store.upsert_intent_hypothesis(i_late)

    # 3. World Claims
    c_early = WorldClaim(
        id=uuid4(),
        claim_text="Seattle tech minimum compensation 2024",
        observed_timestamp=t_early,
        embedding=emb_early,
    )
    c_late = WorldClaim(
        id=uuid4(),
        claim_text="Amsterdam 30 percent ruling revision 2025",
        observed_timestamp=t_late,
        embedding=emb_late,
    )
    mem_store.insert_world_claim(c_early)
    mem_store.insert_world_claim(c_late)

    # 4. Bi-Temporal Graph Edges
    mem_graph.upsert_node("Person", "user", "User", privacy_tier="local_only")
    mem_graph.upsert_node("City", "seattle", "Seattle", privacy_tier="local_only")
    mem_graph.upsert_node("City", "amsterdam", "Amsterdam", privacy_tier="local_only")

    e1 = mem_graph.assert_edge(
        "user", "LIVES_IN", "seattle",
        valid_at=t_early,
        source_event_id="evt-early", privacy_tier="local_only"
    )
    mem_graph.invalidate_edge(e1, invalid_at=t_late, by_event_id="evt-late")
    mem_graph.assert_edge(
        "user", "LIVES_IN", "amsterdam",
        valid_at=t_late,
        source_event_id="evt-late", privacy_tier="local_only"
    )

    # Direct store queries with as_of=t_mid
    vec_res = mem_store.search_memories_vector(emb_late, as_of=t_mid, limit=10)
    assert all("Amsterdam" not in r[0].summary for r in vec_res)
    assert any("Seattle" in r[0].summary for r in vec_res)

    fts_res = mem_store.search_memories_fts("Amsterdam", as_of=t_mid, limit=10)
    assert len(fts_res) == 0

    claim_res = mem_store.search_world_claims("Amsterdam", as_of=t_mid, limit=10)
    assert len(claim_res) == 0

    # HybridRetriever query with as_of=t_mid
    req = RetrieveRequest(query="Where does user live and what to learn?", as_of=t_mid, max_privacy_tier="local_only")
    resp = retriever.retrieve(req)

    # Only early facts/intents/claims valid at t_mid may appear
    assert any("Seattle" in f for f in resp.confirmed_facts)
    assert not any("Amsterdam" in f for f in resp.confirmed_facts)

    assert any(h["title"] == "Learn Golang concurrency" for h in resp.active_hypotheses)
    assert not any(h["title"] == "Learn Rust Tokio async" for h in resp.active_hypotheses)

    assert not any("Amsterdam" in c["claim_text"] for c in resp.world_claims)


def test_short_token_stopwords_do_not_falsely_match_skills_or_hypotheses(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
    compiler: BriefCompiler,
):
    """Verifies short 2-letter tokens ('in', 'at', 'to', 'on') do not falsely match skills or hypotheses via substring."""
    # Write skill with trigger 'testing'
    compiler.write_procedural_skill(
        name="Python Unit Testing Standards",
        slug="python-testing",
        privacy_tier="local_only",
        triggers=["testing"],
        guidance="Always write pytest test suites.",
    )
    compiler.write_procedural_skill(
        name="Rust Tokio Async Guide",
        slug="rust-async",
        privacy_tier="local_only",
        triggers=["rust", "tokio"],
        guidance="Use Tokio runtime for async tasks.",
    )

    # Intent with title containing 'in' as part of other words like 'Internship'
    intent = IntentHypothesis(
        id=uuid4(),
        title="Engineering Internship in Berlin",
        latent_goal="Gain European software engineering experience",
        privacy_tier="local_only",
        status="active",
        confidence=0.7,
    )
    mem_store.upsert_intent_hypothesis(intent)

    # Query with stopwords and short words: 'in' is inside 'testing' as substring!
    # With whole-word matching, 'in', 'at', 'on', 'to' must NOT trigger 'testing'!
    req = RetrieveRequest(
        query="I am in Berlin at work on vacation to relax",
        max_privacy_tier="local_only",
    )
    resp = retriever.retrieve(req)

    # 'testing' skill must NOT be triggered by 'in'
    skill_slugs = [s["slug"] for s in resp.procedural_skills]
    assert "python-testing" not in skill_slugs
    assert "rust-async" not in skill_slugs

    # Pure stopword query must not falsely boost overlap scores
    req_stopwords = RetrieveRequest(
        query="at to on in",
        max_privacy_tier="local_only",
    )
    resp_stopwords = retriever.retrieve(req_stopwords)
    assert "python-testing" not in [s["slug"] for s in resp_stopwords.procedural_skills]

    # Meaningful domain query properly matches
    req_valid = RetrieveRequest(
        query="python unit testing guidelines",
        max_privacy_tier="local_only",
    )
    resp_valid = retriever.retrieve(req_valid)
    assert "python-testing" in [s["slug"] for s in resp_valid.procedural_skills]


def test_orthogonal_queries_filter_hypotheses_and_match_relevant(
    retriever: HybridRetriever,
    mem_store: PostgresMemoryStore,
):
    """Verifies queries with no token/entity overlap return zero hypotheses, while matching queries return them."""
    intent_tokyo = IntentHypothesis(
        id=uuid4(),
        title="Move to Tokyo Japan",
        latent_goal="Find software engineer role in Shibuya Tokyo",
        related_entities=["tokyo", "japan"],
        privacy_tier="local_only",
        status="active",
        confidence=0.85,
    )
    mem_store.upsert_intent_hypothesis(intent_tokyo)

    # 1. Orthogonal query: completely unrelated tokens
    resp_ortho = retriever.retrieve(
        RetrieveRequest(query="baking chocolate chip sourdough bread", max_privacy_tier="local_only")
    )
    assert len(resp_ortho.active_hypotheses) == 0

    # 2. Matching query: title/goal overlap
    resp_match = retriever.retrieve(
        RetrieveRequest(query="software engineering roles in Tokyo", max_privacy_tier="local_only")
    )
    assert len(resp_match.active_hypotheses) == 1
    assert resp_match.active_hypotheses[0]["title"] == "Move to Tokyo Japan"

    # 3. Empty/stopword query: fallback returns active hypothesis
    resp_empty = retriever.retrieve(
        RetrieveRequest(query="and the of", max_privacy_tier="local_only")
    )
    assert len(resp_empty.active_hypotheses) == 1


@pytest.mark.skipif(
    not is_service_connectable("127.0.0.1", 5433) or not is_service_connectable("127.0.0.1", 6380),
    reason="Requires live Postgres :5433 and FalkorDB :6380",
)
def test_live_retrieval_integration(tmp_path: Path):
    """Integration verification against live Docker Postgres + FalkorDB."""
    cfg = load_config(tmp_path)
    store = PostgresMemoryStore(config=cfg)
    store.ensure_schema()
    graph = BiTemporalGraphStore(config=cfg)
    compiler = BriefCompiler(pime_dir=cfg.pime_dir, store=store, graph=graph)
    gateway = ModelGateway(config=cfg, test_mode=True)
    retriever = HybridRetriever(
        config=cfg,
        store=store,
        graph=graph,
        gateway=gateway,
        brief_compiler=compiler,
    )

    try:
        mem = MemoryRecord(
            id=uuid4(),
            plane="semantic",
            privacy_tier="local_only",
            summary="Live integration testing memory for hybrid retriever",
            status="active",
            embedding=gateway.embed("Live integration testing memory"),
        )
        store.insert_memory(mem)

        res = retriever.retrieve(RetrieveRequest(query="hybrid retriever live testing", max_privacy_tier="local_only"))
        assert len(res.confirmed_facts) >= 1
        assert any("Live integration" in f for f in res.confirmed_facts)
    finally:
        store.close()
        gateway.close()
        try:
            graph.delete_graph()
        except Exception:
            pass
