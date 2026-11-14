"""Tests for Bi-Temporal FalkorDB Graph Engine and Personalized PageRank."""

from datetime import datetime, timezone
import socket
from typing import Any
import pytest

from pime_brain.config import BrainConfig, load_config
from pime_brain.graph import (
    BiTemporalGraphStore,
    allowed_tiers_for,
    create_in_memory_graph,
)


def is_falkordb_connectable(host: str = "127.0.0.1", port: int = 6380) -> bool:
    """Helper to check whether FalkorDB on 127.0.0.1:6380 can be reached."""
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except (OSError, PermissionError):
        return False


@pytest.fixture
def mem_store() -> BiTemporalGraphStore:
    """Provides a clean in-memory BiTemporalGraphStore for hermetic unit testing."""
    return BiTemporalGraphStore.create_in_memory(graph_name="test_brain_graph")


# ============================================================================
# Cypher Injection Safety & Node/Edge Validation
# ============================================================================


def test_cypher_injection_safety_and_label_validation(mem_store: BiTemporalGraphStore):
    """Verify labels and relation types with invalid characters are rejected."""
    # Invalid labels
    with pytest.raises(ValueError, match="Invalid node label"):
        mem_store.upsert_node("Person; DROP TABLE", "alice", "Alice")

    with pytest.raises(ValueError, match="Invalid node label"):
        mem_store.upsert_node("123BadLabel", "alice", "Alice")

    with pytest.raises(ValueError, match="Invalid node label"):
        mem_store.upsert_node("Label with space", "alice", "Alice")

    # Valid label
    mem_store.upsert_node("Person", "alice", "Alice")
    node = mem_store.get_node("alice")
    assert node is not None
    assert node["slug"] == "alice"
    assert node["name"] == "Alice"
    assert node["label"] == "Person"

    mem_store.upsert_node("Place", "berlin", "Berlin")

    # Invalid rel_type
    t = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="Invalid relationship type"):
        mem_store.assert_edge(
            "alice",
            "REL-TYPE; DELETE",
            "berlin",
            valid_at=t,
            source_event_id="evt-1",
            confidence=1.0,
            privacy_tier="local_only",
        )

    with pytest.raises(ValueError, match="Invalid relationship type"):
        mem_store.assert_edge(
            "alice",
            "123_INVALID",
            "berlin",
            valid_at=t,
            source_event_id="evt-1",
            confidence=1.0,
            privacy_tier="local_only",
        )

    # Valid rel_type
    edge_id = mem_store.assert_edge(
        "alice",
        "LIVES_IN",
        "berlin",
        valid_at=t,
        source_event_id="evt-1",
        confidence=1.0,
        privacy_tier="local_only",
    )
    assert isinstance(edge_id, str)
    assert len(edge_id) > 0


def test_assert_edge_missing_endpoint_nodes(mem_store: BiTemporalGraphStore):
    """Verify asserting edge between nonexistent nodes raises ValueError."""
    t = datetime.now(timezone.utc)
    mem_store.upsert_node("Person", "bob", "Bob")

    with pytest.raises(ValueError, match="Destination node not found"):
        mem_store.assert_edge(
            "bob",
            "KNOWS",
            "charlie",
            valid_at=t,
            source_event_id="evt-1",
            confidence=1.0,
            privacy_tier="local_only",
        )

    with pytest.raises(ValueError, match="Source node not found"):
        mem_store.assert_edge(
            "nonexistent",
            "KNOWS",
            "bob",
            valid_at=t,
            source_event_id="evt-1",
            confidence=1.0,
            privacy_tier="local_only",
        )


# ============================================================================
# Bi-Temporal Edge Invalidation & as_of Semantics
# ============================================================================


def test_bitemporal_exclusive_edge_invalidation(mem_store: BiTemporalGraphStore):
    """Verify exclusive_rel=True invalidates older active edge without deleting it."""
    # Step 1: Create user, bangalore, berlin
    mem_store.upsert_node("Person", "user", "User", privacy_tier="local_only")
    mem_store.upsert_node("City", "bangalore", "Bangalore", privacy_tier="local_only")
    mem_store.upsert_node("City", "berlin", "Berlin", privacy_tier="local_only")

    t1 = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2025, 6, 1, 10, 0, tzinfo=timezone.utc)

    # Step 2: Assert (user)-[:LIVES_IN {exclusive_rel: True}]->(bangalore) at t1
    edge_id_1 = mem_store.assert_edge(
        "user",
        "LIVES_IN",
        "bangalore",
        valid_at=t1,
        source_event_id="evt-1",
        confidence=0.9,
        privacy_tier="local_only",
        exclusive_rel=True,
    )

    # At t1 or as_of=None: Bangalore is active
    edges_now = mem_store.get_edges("user", "LIVES_IN", as_of=None)
    assert len(edges_now) == 1
    assert edges_now[0]["dst_slug"] == "bangalore"
    assert edges_now[0]["invalid_at"] is None

    edges_at_t1 = mem_store.get_edges("user", "LIVES_IN", as_of=t1)
    assert len(edges_at_t1) == 1
    assert edges_at_t1[0]["dst_slug"] == "bangalore"

    # Step 3: Later assert (user)-[:LIVES_IN {exclusive_rel: True}]->(berlin) at t2
    edge_id_2 = mem_store.assert_edge(
        "user",
        "LIVES_IN",
        "berlin",
        valid_at=t2,
        source_event_id="evt-2",
        confidence=0.95,
        privacy_tier="local_only",
        exclusive_rel=True,
    )

    # Step 4: Verify bi-temporal state
    # Older Bangalore edge is NOT deleted, but has invalid_at = t2.timestamp()
    all_bangalore_edges = mem_store.get_edges("user", "LIVES_IN", dst_slug="bangalore", include_invalid=True)
    assert len(all_bangalore_edges) == 1
    assert all_bangalore_edges[0]["invalid_at"] == t2.timestamp()
    assert all_bangalore_edges[0]["invalidated_by_event_id"] == "evt-2"

    # as_of=earlier (e.g. 2025-03-01) returns Bangalore
    earlier = datetime(2025, 3, 1, 0, 0, tzinfo=timezone.utc)
    edges_earlier = mem_store.get_edges("user", "LIVES_IN", as_of=earlier)
    assert len(edges_earlier) == 1
    assert edges_earlier[0]["dst_slug"] == "bangalore"

    # as_of=None (current) returns Berlin
    edges_current = mem_store.get_edges("user", "LIVES_IN", as_of=None)
    assert len(edges_current) == 1
    assert edges_current[0]["dst_slug"] == "berlin"
    assert edges_current[0]["invalid_at"] is None

    # as_of before t1 returns nothing
    before_t1 = datetime(2024, 12, 1, 0, 0, tzinfo=timezone.utc)
    edges_before = mem_store.get_edges("user", "LIVES_IN", as_of=before_t1)
    assert len(edges_before) == 0


def test_bitemporal_out_of_order_exclusive_edge_assertion(mem_store: BiTemporalGraphStore):
    """Verify asserting older historical edge after newer edge sets invalid_at to future edge's valid_at."""
    mem_store.upsert_node("Person", "user", "User", privacy_tier="local_only")
    mem_store.upsert_node("City", "bangalore", "Bangalore", privacy_tier="local_only")
    mem_store.upsert_node("City", "berlin", "Berlin", privacy_tier="local_only")

    t1 = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2025, 6, 1, 10, 0, tzinfo=timezone.utc)

    # Step 1: Assert newer event T2 (Berlin) FIRST
    edge_id_2 = mem_store.assert_edge(
        "user",
        "LIVES_IN",
        "berlin",
        valid_at=t2,
        source_event_id="evt-2",
        confidence=0.95,
        privacy_tier="local_only",
        exclusive_rel=True,
    )

    # Step 2: Out-of-order arrival of older historical event T1 (Bangalore, T1 < T2)
    edge_id_1 = mem_store.assert_edge(
        "user",
        "LIVES_IN",
        "bangalore",
        valid_at=t1,
        source_event_id="evt-1",
        confidence=0.9,
        privacy_tier="local_only",
        exclusive_rel=True,
    )

    # Step 3: Verify Berlin's invalid_at remains None (never invalidated by older arrival)
    berlin_edges = mem_store.get_edges("user", "LIVES_IN", dst_slug="berlin", include_invalid=True)
    assert len(berlin_edges) == 1
    assert berlin_edges[0]["invalid_at"] is None
    assert berlin_edges[0]["invalidated_by_event_id"] is None

    # Step 4: Verify Bangalore's invalid_at was bounded by T2 (Berlin's valid_at)
    bangalore_edges = mem_store.get_edges("user", "LIVES_IN", dst_slug="bangalore", include_invalid=True)
    assert len(bangalore_edges) == 1
    assert bangalore_edges[0]["valid_at"] == t1.timestamp()
    assert bangalore_edges[0]["invalid_at"] == t2.timestamp()
    assert bangalore_edges[0]["invalidated_by_event_id"] == "evt-2"
    assert bangalore_edges[0]["valid_at"] <= bangalore_edges[0]["invalid_at"]

    # Step 5: Query semantics
    # as_of=None returns ONLY Berlin
    edges_now = mem_store.get_edges("user", "LIVES_IN", as_of=None)
    assert len(edges_now) == 1
    assert edges_now[0]["dst_slug"] == "berlin"

    # as_of between T1 and T2 (e.g. 2025-03-01) returns ONLY Bangalore
    between = datetime(2025, 3, 1, 0, 0, tzinfo=timezone.utc)
    edges_between = mem_store.get_edges("user", "LIVES_IN", as_of=between)
    assert len(edges_between) == 1
    assert edges_between[0]["dst_slug"] == "bangalore"

    # as_of after T2 returns ONLY Berlin
    after_t2 = datetime(2025, 7, 1, 0, 0, tzinfo=timezone.utc)
    edges_after = mem_store.get_edges("user", "LIVES_IN", as_of=after_t2)
    assert len(edges_after) == 1
    assert edges_after[0]["dst_slug"] == "berlin"

    # as_of before T1 returns nothing
    before_t1 = datetime(2024, 12, 1, 0, 0, tzinfo=timezone.utc)
    edges_before = mem_store.get_edges("user", "LIVES_IN", as_of=before_t1)
    assert len(edges_before) == 0


def test_manual_edge_invalidation(mem_store: BiTemporalGraphStore):
    """Verify invalidate_edge marks edge inactive from given timestamp."""
    mem_store.upsert_node("Person", "user", "User")
    mem_store.upsert_node("Project", "proj_x", "Project X")

    t1 = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    edge_id = mem_store.assert_edge(
        "user",
        "WORKS_ON",
        "proj_x",
        valid_at=t1,
        source_event_id="evt-start",
        confidence=1.0,
        privacy_tier="local_only",
    )

    t2 = datetime(2025, 5, 1, 0, 0, tzinfo=timezone.utc)
    mem_store.invalidate_edge(edge_id, invalid_at=t2, by_event_id="evt-stop")

    # Inactive currently
    current = mem_store.get_edges("user", "WORKS_ON", as_of=None)
    assert len(current) == 0

    # Active in March 2025
    active_in_march = mem_store.get_edges("user", "WORKS_ON", as_of=datetime(2025, 3, 1, tzinfo=timezone.utc))
    assert len(active_in_march) == 1
    assert active_in_march[0]["edge_id"] == edge_id


# ============================================================================
# Seed Slugs Matching & Privacy Tier Lattice
# ============================================================================


def test_allowed_tiers_lattice():
    """Verify privacy tier lattice levels."""
    assert allowed_tiers_for("public") == {"public"}
    assert allowed_tiers_for("sanitized_cloud") == {"public", "sanitized_cloud"}
    assert allowed_tiers_for("local_only") == {"public", "sanitized_cloud", "local_only"}


def test_match_seed_slugs_and_privacy_tiers(mem_store: BiTemporalGraphStore):
    """Verify match_seed_slugs matches names, slugs, aliases, respecting privacy tier."""
    mem_store.upsert_node(
        "Skill",
        "python",
        "Python Programming",
        aliases=["py", "python3"],
        privacy_tier="public",
    )
    mem_store.upsert_node(
        "Country",
        "germany",
        "Germany",
        aliases=["de", "deutschland"],
        privacy_tier="sanitized_cloud",
    )
    mem_store.upsert_node(
        "Secret",
        "salary_intel",
        "Target Compensation Intel",
        aliases=["salary_band", "comp"],
        privacy_tier="local_only",
    )

    # Exact token / alias match on public
    res1 = mem_store.match_seed_slugs(["python3"], max_privacy_tier="public")
    assert res1 == ["python"]

    # Match germany via alias with sanitized_cloud
    res2 = mem_store.match_seed_slugs(["deutschland"], max_privacy_tier="sanitized_cloud")
    assert res2 == ["germany"]

    # Public cannot see sanitized_cloud germany
    res2_pub = mem_store.match_seed_slugs(["deutschland"], max_privacy_tier="public")
    assert res2_pub == []

    # Local only node match
    res3 = mem_store.match_seed_slugs(["salary_band"], max_privacy_tier="local_only")
    assert res3 == ["salary_intel"]

    # Sanitized cloud cannot see local_only
    res3_cloud = mem_store.match_seed_slugs(["salary_band"], max_privacy_tier="sanitized_cloud")
    assert res3_cloud == []

    # Substring name match
    res4 = mem_store.match_seed_slugs(["Compensation"], max_privacy_tier="local_only")
    assert res4 == ["salary_intel"]


def test_match_seed_slugs_avoids_short_stopword_substring_false_positives(mem_store: BiTemporalGraphStore):
    """Verifies short stopwords ('in', 'at', 'to', 'on') do not match entities containing them as substrings."""
    mem_store.upsert_node("Service", "admin_service", "System Administration", privacy_tier="public")
    mem_store.upsert_node("Service", "integration_suite", "Continuous Integration", privacy_tier="public")
    mem_store.upsert_node("Framework", "tokio_runtime", "Tokio Async Engine", privacy_tier="public")
    mem_store.upsert_node("Database", "postgresql", "PostgreSQL Database", aliases=["postgres_db"], privacy_tier="public")

    # Short tokens 'in', 'at', 'to', 'on' must NOT match 'admin_service', 'integration_suite', 'tokio_runtime'
    assert mem_store.match_seed_slugs(["in"], max_privacy_tier="public") == []
    assert mem_store.match_seed_slugs(["at"], max_privacy_tier="public") == []
    assert mem_store.match_seed_slugs(["to"], max_privacy_tier="public") == []
    assert mem_store.match_seed_slugs(["on"], max_privacy_tier="public") == []

    # Legitimate sub-token / prefix match (>= 4 chars) matches postgresql
    res_pg = mem_store.match_seed_slugs(["postgres"], max_privacy_tier="public")
    assert res_pg == ["postgresql"]

    # Slug parts matching (>= 3 chars) matches 'admin' or 'integration'
    assert mem_store.match_seed_slugs(["admin"], max_privacy_tier="public") == ["admin_service"]
    assert mem_store.match_seed_slugs(["integration"], max_privacy_tier="public") == ["integration_suite"]


# ============================================================================
# Personalized PageRank & Multi-Hop Expansion
# ============================================================================


def test_expand_pagerank_multi_hop_discovery(mem_store: BiTemporalGraphStore):
    """Verify expand_pagerank(["python", "germany"]) discovers 2-hop python -> backend_dev -> eu_blue_card_claim."""
    # Setup graph nodes
    mem_store.upsert_node("Skill", "python", "Python", privacy_tier="public")
    mem_store.upsert_node("Country", "germany", "Germany", privacy_tier="public")
    mem_store.upsert_node("Role", "backend_dev", "Backend Developer", privacy_tier="public")
    mem_store.upsert_node("WorldClaim", "eu_blue_card_claim", "EU Blue Card Eligibility", privacy_tier="public")
    mem_store.upsert_node("Topic", "unrelated_cooking", "Cooking Recipes", privacy_tier="public")
    mem_store.upsert_node("Topic", "recipe", "Pasta Recipe", privacy_tier="public")

    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    # 2-hop chain: python -> backend_dev -> eu_blue_card_claim
    mem_store.assert_edge(
        "python",
        "RELEVANT_TO",
        "backend_dev",
        valid_at=t0,
        source_event_id="evt-1",
        confidence=0.9,
        privacy_tier="public",
    )
    mem_store.assert_edge(
        "backend_dev",
        "QUALIFIES_FOR",
        "eu_blue_card_claim",
        valid_at=t0,
        source_event_id="evt-2",
        confidence=0.95,
        privacy_tier="public",
    )
    mem_store.assert_edge(
        "germany",
        "OFFERS",
        "eu_blue_card_claim",
        valid_at=t0,
        source_event_id="evt-3",
        confidence=1.0,
        privacy_tier="public",
    )
    # Unrelated disconnected edge
    mem_store.assert_edge(
        "unrelated_cooking",
        "CONTAINS",
        "recipe",
        valid_at=t0,
        source_event_id="evt-unrelated",
        confidence=0.9,
        privacy_tier="public",
    )

    # Run Personalized PageRank expansion from seeds
    results = mem_store.expand_pagerank(
        seed_slugs=["python", "germany"],
        max_hops=2,
        max_privacy_tier="public",
        top_k=10,
    )

    ranked_slugs = [r["slug"] for r in results]
    assert "backend_dev" in ranked_slugs
    assert "eu_blue_card_claim" in ranked_slugs
    # Unrelated components must not be returned (or have 0 score)
    assert "unrelated_cooking" not in ranked_slugs
    assert "recipe" not in ranked_slugs

    # Verify structured fields
    for r in results:
        assert "slug" in r
        assert "name" in r
        assert "label" in r
        assert "privacy_tier" in r
        assert "score" in r
        assert "edges" in r
        assert "facts" in r
        assert isinstance(r["score"], float)
        assert r["score"] > 0

    # eu_blue_card_claim should have connecting facts connecting backend_dev and germany
    claim_entry = next(r for r in results if r["slug"] == "eu_blue_card_claim")
    facts_str = " ".join(claim_entry["facts"])
    assert "backend_dev" in facts_str or "germany" in facts_str


def test_expand_pagerank_privacy_tier_exclusion(mem_store: BiTemporalGraphStore):
    """Verify expand_pagerank strictly excludes local_only nodes and edges when max_privacy_tier='sanitized_cloud'."""
    mem_store.upsert_node("Person", "user", "User", privacy_tier="sanitized_cloud")
    mem_store.upsert_node("Skill", "public_skill", "Public Python Skill", privacy_tier="public")
    mem_store.upsert_node("Secret", "confidential_intel", "Local Only Confidential Intel", privacy_tier="local_only")

    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    mem_store.assert_edge(
        "user",
        "HAS_SKILL",
        "public_skill",
        valid_at=t0,
        source_event_id="evt-pub",
        confidence=1.0,
        privacy_tier="public",
    )
    mem_store.assert_edge(
        "user",
        "HAS_SECRET",
        "confidential_intel",
        valid_at=t0,
        source_event_id="evt-priv",
        confidence=1.0,
        privacy_tier="local_only",
    )

    # Query with sanitized_cloud
    results = mem_store.expand_pagerank(
        seed_slugs=["user"],
        max_privacy_tier="sanitized_cloud",
    )
    result_slugs = [r["slug"] for r in results]
    assert "user" in result_slugs
    assert "public_skill" in result_slugs
    assert "confidential_intel" not in result_slugs

    # Edge to confidential_intel must not appear in any facts
    for r in results:
        for f in r["facts"]:
            assert "confidential_intel" not in f


# ============================================================================
# Pruning by Event IDs & Orphan Deletion
# ============================================================================


def test_prune_by_event_ids_removes_edges_and_orphans(mem_store: BiTemporalGraphStore):
    """Verify prune_by_event_ids deletes sourced edges, cleans invalidation traces, and deletes orphaned nodes."""
    mem_store.upsert_node("Person", "user", "User")
    mem_store.upsert_node("Topic", "temp_topic", "Temporary Topic")
    mem_store.upsert_node("Topic", "retained_topic", "Retained Topic")

    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    t1 = datetime(2025, 2, 1, tzinfo=timezone.utc)

    # Edge to be pruned
    edge_to_prune = mem_store.assert_edge(
        "user",
        "EXPLORED",
        "temp_topic",
        valid_at=t0,
        source_event_id="evt-prune-me",
        confidence=1.0,
    )
    # Edge to keep
    edge_to_keep = mem_store.assert_edge(
        "user",
        "EXPLORED",
        "retained_topic",
        valid_at=t0,
        source_event_id="evt-keep-me",
        confidence=1.0,
    )
    # Invalidate edge_to_keep using the prune event
    mem_store.invalidate_edge(edge_to_keep, invalid_at=t1, by_event_id="evt-prune-me")

    # Before prune: edge_to_keep is invalid
    edges_now_before = mem_store.get_edges("user", "EXPLORED", dst_slug="retained_topic", as_of=None)
    assert len(edges_now_before) == 0

    # Prune evt-prune-me
    pruned_count = mem_store.prune_by_event_ids(["evt-prune-me"])
    assert pruned_count >= 1

    # 1. Edge to temp_topic was deleted
    assert mem_store.get_edges(src_slug="user", dst_slug="temp_topic", include_invalid=True) == []

    # 2. temp_topic has 0 edges left, so it was deleted as an orphan!
    assert mem_store.get_node("temp_topic") is None

    # 3. user and retained_topic still have an edge, so they are NOT deleted
    assert mem_store.get_node("user") is not None
    assert mem_store.get_node("retained_topic") is not None

    # 4. Invalidation on edge_to_keep was cleared because invalidating event was pruned
    edges_now_after = mem_store.get_edges("user", "EXPLORED", dst_slug="retained_topic", as_of=None)
    assert len(edges_now_after) == 1
    assert edges_now_after[0]["edge_id"] == edge_to_keep
    assert edges_now_after[0]["invalid_at"] is None


def test_delete_graph_idempotent_on_empty_key():
    """Verify delete_graph() gracefully handles FalkorDB empty-key ResponseError."""
    from unittest.mock import MagicMock

    mock_graph = MagicMock()
    mock_graph.delete.side_effect = Exception("Invalid graph operation on empty key")

    store = BiTemporalGraphStore(graph=mock_graph)
    # Must not raise when empty key error occurs
    store.delete_graph()
    mock_graph.delete.assert_called_once()

    # Verify unrelated errors are still raised
    mock_graph.delete.side_effect = RuntimeError("Fatal DB failure")
    with pytest.raises(RuntimeError, match="Fatal DB failure"):
        store.delete_graph()


# ============================================================================
# Live FalkorDB Integration Test (gated on socket reachability)
# ============================================================================


def test_live_falkordb_integration():
    """Live FalkorDB test against docker container on 127.0.0.1:6380 (skipped if not reachable)."""
    if not is_falkordb_connectable("127.0.0.1", 6380):
        pytest.skip("FalkorDB on 127.0.0.1:6380 is not reachable (sandbox or container stopped)")

    config = load_config()
    test_graph_name = "test_brain_graph_live"
    store = BiTemporalGraphStore(config, graph_name=test_graph_name)

    try:
        # 1. Clean slate
        store.delete_graph()

        # 2. Upsert nodes
        store.upsert_node("Person", "user", "User Live", privacy_tier="public")
        store.upsert_node("City", "berlin", "Berlin Live", privacy_tier="public")
        store.upsert_node("City", "bangalore", "Bangalore Live", privacy_tier="public")

        # 3. Assert exclusive edge
        t1 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        t2 = datetime(2025, 6, 1, tzinfo=timezone.utc)
        store.assert_edge(
            "user", "LIVES_IN", "bangalore",
            valid_at=t1, source_event_id="live-1",
            confidence=0.9, privacy_tier="public", exclusive_rel=True,
        )
        store.assert_edge(
            "user", "LIVES_IN", "berlin",
            valid_at=t2, source_event_id="live-2",
            confidence=0.95, privacy_tier="public", exclusive_rel=True,
        )

        # 3b. Assert older historical edge out-of-order (Munich at t0 < t1)
        t0 = datetime(2024, 6, 1, tzinfo=timezone.utc)
        store.upsert_node("City", "munich", "Munich Live", privacy_tier="public")
        store.assert_edge(
            "user", "LIVES_IN", "munich",
            valid_at=t0, source_event_id="live-0",
            confidence=0.85, privacy_tier="public", exclusive_rel=True,
        )
        munich_edges = store.get_edges("user", "LIVES_IN", dst_slug="munich", include_invalid=True)
        assert len(munich_edges) == 1
        assert munich_edges[0]["invalid_at"] == t1.timestamp()
        assert munich_edges[0]["invalidated_by_event_id"] == "live-1"

        # 4. Check as_of semantics
        earlier = datetime(2025, 3, 1, tzinfo=timezone.utc)
        edges_earlier = store.get_edges("user", "LIVES_IN", as_of=earlier)
        assert len(edges_earlier) == 1
        assert edges_earlier[0]["dst_slug"] == "bangalore"

        edges_now = store.get_edges("user", "LIVES_IN", as_of=None)
        assert len(edges_now) == 1
        assert edges_now[0]["dst_slug"] == "berlin"

        # 5. PageRank expansion
        results = store.expand_pagerank(["user"], as_of=None, max_hops=1)
        assert len(results) >= 1
        discovered_slugs = [r["slug"] for r in results]
        assert "berlin" in discovered_slugs
        assert "bangalore" not in discovered_slugs  # bangalore is currently invalid
        assert "munich" not in discovered_slugs     # munich is currently invalid

        # 6. Prune
        pruned = store.prune_by_event_ids(["live-0", "live-1", "live-2"])
        assert pruned >= 1

    finally:
        # Cleanup isolated live graph
        try:
            store.delete_graph()
        except Exception:
            pass

