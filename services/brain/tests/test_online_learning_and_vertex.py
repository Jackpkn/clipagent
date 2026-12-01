"""Tests for Vertex Express API key routing, temporal history recall, and online direct memory."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import httpx
from fastapi.testclient import TestClient

from pime_brain.api import create_app
from pime_brain.briefs import BriefCompiler
from pime_brain.config import load_config
from pime_brain.db import PostgresMemoryStore, create_in_memory_connection_factory
from pime_brain.graph import BiTemporalGraphStore, create_in_memory_graph
from pime_brain.llm import ModelGateway
from pime_brain.models import EventIn, RetrieveRequest
from pime_brain.retrieval import HybridRetriever


def test_vertex_express_api_key_routes_to_aiplatform(tmp_path: Path) -> None:
    """AQ.* Vertex Express API keys must hit aiplatform.googleapis.com, not AI Studio."""
    cfg = load_config(pime_dir=tmp_path)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "vertex ok"}]}}]},
        )

    gw = ModelGateway(
        cfg,
        transport=httpx.MockTransport(handler),
        cloud_api_key="AQ.Ab8TestVertexExpressKey1234567890",
        cloud_model="gemini-4-argon",
        vertex_adc_path=tmp_path / "missing_adc.json",
    )
    out = gw.complete_text("hello", privacy_tier="public")
    assert out == "vertex ok"
    assert len(seen_urls) == 1
    assert "aiplatform.googleapis.com/v1beta1/publishers/google/models/gemini-4-argon:generateContent" in seen_urls[0]
    assert "generativelanguage.googleapis.com" not in seen_urls[0]


def test_retrieval_returns_browsing_history_even_without_keyword_overlap(tmp_path: Path) -> None:
    """Asking about browsing history must return browser_visit/browser_search events even with 0 token overlap."""
    cfg = load_config(pime_dir=tmp_path)
    store = PostgresMemoryStore(cfg, connection_factory=create_in_memory_connection_factory())
    store.ensure_schema()
    graph = BiTemporalGraphStore(cfg, graph=create_in_memory_graph())
    gw = ModelGateway(cfg, test_mode=True)
    bc = BriefCompiler(cfg.pime_dir, store, graph)
    retriever = HybridRetriever(cfg, store, graph, gw, bc)

    ev = EventIn(
        source="browser_visit",
        event_type="page_visit",
        timestamp=datetime.now(timezone.utc),
        domain_or_app="cnbctv18.com",
        title="Gold price crash on MCX",
        content_text="MCX gold fell 4% to Rs 1.22 lakh per 10g.",
        privacy_tier="local_only",
    )
    rec, _ = store.ingest_event(ev)
    # Even after consolidation, recent browsing recall must still find it!
    store.mark_events_consolidated([rec.id])

    # Must work in ANY language/script without hardcoded English intent regexes!
    for query in (
        "what is my personal browsing history?",
        "मैंने आज क्या ब्राउज़ किया?",
        "最近何を見た？",
    ):
        resp = retriever.retrieve(
            RetrieveRequest(query=query, max_privacy_tier="local_only")
        )
        assert len(resp.recent_events) == 1
        assert resp.recent_events[0]["source"] == "browser_visit"
        assert "Gold price crash" in resp.recent_events[0]["title"]


def test_direct_memory_and_recent_events_endpoints(tmp_path: Path) -> None:
    """POST /v1/memories/direct saves immediately into L0 + retrieval; POST /v1/events/recent filters cleanly."""
    cfg = replace(load_config(pime_dir=tmp_path), auth_token="test-secret-token")
    store = PostgresMemoryStore(cfg, connection_factory=create_in_memory_connection_factory())
    store.ensure_schema()
    graph = BiTemporalGraphStore(cfg, graph=create_in_memory_graph())
    gw = ModelGateway(cfg, test_mode=True)
    bc = BriefCompiler(cfg.pime_dir, store, graph)

    app = create_app(config=cfg, store=store, graph=graph, gateway=gw, brief_compiler=bc, start_scheduler=False)
    client = TestClient(app)
    headers = {"Authorization": "Bearer test-secret-token"}

    # 1. Direct procedural feedback rule + semantic fact
    r1 = client.post(
        "/v1/memories/direct",
        headers=headers,
        json={
            "summary": "Always use Vertex Express API key endpoint for Gemini calls",
            "detail": "User uses AQ.* Vertex API key, never AI Studio key.",
            "plane": "procedural",
            "privacy_tier": "local_only",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "saved"

    # L0 brief immediately reflects learned rule
    l0 = client.get("/v1/briefs/l0", headers=headers)
    assert l0.status_code == 200
    assert "Vertex Express API key" in l0.text

    # 2. Ingest a browser event and query via /v1/events/recent
    r_ev = client.post(
        "/v1/events",
        headers=headers,
        json={
            "source": "browser_visit",
            "event_type": "page_visit",
            "domain_or_app": "docs.andiai.com",
            "title": "Andi Search API Docs",
            "content_text": "Search and fetch endpoints",
            "privacy_tier": "local_only",
        },
    )
    assert r_ev.status_code == 202

    recent = client.post(
        "/v1/events/recent",
        headers=headers,
        json={"sources": ["browser_visit", "browser_search"], "limit": 5},
    )
    assert recent.status_code == 200
    body = recent.json()
    assert body["count"] == 1
    assert body["events"][0]["title"] == "Andi Search API Docs"
