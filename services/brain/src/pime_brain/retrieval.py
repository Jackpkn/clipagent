"""Deterministic 4-Way Hybrid Retrieval Engine & /v1/ask Synthesis."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any
from uuid import UUID

from pime_brain.briefs import BriefCompiler, _parse_yaml_frontmatter
from pime_brain.config import BrainConfig, PrivacyTier
from pime_brain.db import PostgresMemoryStore, _dt_le
from pime_brain.graph import BiTemporalGraphStore, allowed_tiers_for
from pime_brain.llm import ModelGateway
from pime_brain.models import (
    MemoryRecord,
    RetrieveRequest,
    RetrieveResponse,
)
from pime_brain.scrubber import scrub_secrets

VALID_PRIVACY_TIERS: set[str] = {"local_only", "sanitized_cloud", "public"}

STOPWORDS: set[str] = {
    "a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "as", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "it", "its", "this", "that",
    "these", "those", "i", "you", "he", "she", "we", "they", "me", "my",
    "your", "what", "which", "who", "whom", "whose", "where", "when", "why", "how",
}

SHORT_PROGRAMMING_TERMS: set[str] = {
    "go", "rs", "db", "ml", "ai", "ui", "ci", "cd", "js", "ts", "py", "sh", "os", "ip",
}


def _extract_meaningful_tokens(text: str) -> set[str]:
    """Extracts lowercase word tokens excluding common stopwords and short non-domain words."""
    words = {w.lower() for w in re.findall(r"\b[\w\-]+\b", text) if w.strip()}
    return {w for w in words if w not in STOPWORDS and (len(w) >= 3 or w in SHORT_PROGRAMMING_TERMS)}


class HybridRetriever:
    """Zero-LLM deterministic 4-way hybrid retrieval engine (vector + FTS + Graph PageRank + Intent Hypotheses)

    with separate grounded question-answering synthesis.
    """

    def __init__(
        self,
        config: BrainConfig,
        store: PostgresMemoryStore,
        graph: BiTemporalGraphStore,
        gateway: ModelGateway,
        brief_compiler: BriefCompiler,
    ) -> None:
        self.config = config
        self.store = store
        self.graph = graph
        self.gateway = gateway
        self.brief_compiler = brief_compiler

    def retrieve(self, req: RetrieveRequest) -> RetrieveResponse:
        """Executes zero-LLM 4-way hybrid retrieval merged via Reciprocal Rank Fusion (RRF).

        Strictly enforces:
        1. 0 LLM text/json completions (only embedding is permitted, with offline degradation).
        2. Absolute privacy isolation across briefs, facts, hypotheses, and skills.
        3. Clear separation of Confirmed Facts from Active Hypotheses.
        """
        if req.max_privacy_tier not in VALID_PRIVACY_TIERS:
            raise ValueError(f"Invalid or unrecognized max_privacy_tier: {req.max_privacy_tier!r}")

        allowed_tiers = allowed_tiers_for(req.max_privacy_tier)

        # --------------------------------------------------------------------
        # 1. Deterministic Token & Seed Extraction
        # --------------------------------------------------------------------
        raw_tokens = [t.lower() for t in re.findall(r"\b[\w\-]{2,}\b", req.query) if t.strip()]

        # --------------------------------------------------------------------
        # 2. Embedding (Zero-LLM hot-path; graceful degradation if offline)
        # --------------------------------------------------------------------
        query_embedding: list[float] | None = None
        try:
            query_embedding = self.gateway.embed(req.query)
        except Exception:
            # Graceful degradation when Ollama/embedder is unreachable
            query_embedding = None

        # --------------------------------------------------------------------
        # 3. Branch 1: Dense Vector Similarity (pgvector)
        # --------------------------------------------------------------------
        vector_matches: list[tuple[MemoryRecord, float]] = []
        if query_embedding is not None:
            try:
                vector_matches = self.store.search_memories_vector(
                    query_embedding,
                    max_privacy_tier=req.max_privacy_tier,
                    limit=req.top_k,
                    status="active",
                    as_of=req.as_of,
                )
            except Exception:
                vector_matches = []

        # --------------------------------------------------------------------
        # 4. Branch 2: Lexical Full-Text Search (tsvector / ts_rank)
        # --------------------------------------------------------------------
        fts_matches: list[tuple[MemoryRecord, float]] = []
        if req.query.strip():
            try:
                fts_matches = self.store.search_memories_fts(
                    req.query,
                    max_privacy_tier=req.max_privacy_tier,
                    limit=req.top_k,
                    status="active",
                    as_of=req.as_of,
                )
            except Exception:
                fts_matches = []

        # --------------------------------------------------------------------
        # 5. Branch 3: Bi-Temporal Graph Seed Matching & PageRank Expansion
        # --------------------------------------------------------------------
        seed_slugs = self.graph.match_seed_slugs(raw_tokens, max_privacy_tier=req.max_privacy_tier)
        pagerank_results: list[dict[str, Any]] = []
        if seed_slugs:
            try:
                pagerank_results = self.graph.expand_pagerank(
                    seed_slugs,
                    as_of=req.as_of,
                    max_privacy_tier=req.max_privacy_tier,
                    top_k=req.top_k,
                )
            except Exception:
                pagerank_results = []

        # Collect candidate memories from vector, FTS, and recent active memories
        all_candidate_memories: dict[UUID, MemoryRecord] = {}
        for m, _ in vector_matches:
            if req.as_of is None or _dt_le(m.first_seen_at, req.as_of):
                all_candidate_memories[m.id] = m
        for m, _ in fts_matches:
            if req.as_of is None or _dt_le(m.first_seen_at, req.as_of):
                all_candidate_memories[m.id] = m

        if pagerank_results:
            try:
                recent_mems = self.store.list_memories(
                    max_privacy_tier=req.max_privacy_tier,
                    status="active",
                    limit=50,
                )
                for m in recent_mems:
                    if req.as_of is None or _dt_le(m.first_seen_at, req.as_of):
                        all_candidate_memories[m.id] = m
            except Exception:
                pass

        # Compute graph relevance for candidate memories based on PageRank nodes
        graph_scored_memories: list[tuple[MemoryRecord, float]] = []
        for m in all_candidate_memories.values():
            text_lower = f"{m.summary} {m.detail}".lower()
            g_score = 0.0
            for pr in pagerank_results:
                slug = str(pr.get("slug", "")).lower()
                name = str(pr.get("name", "")).lower()
                score = float(pr.get("score", 0.0))
                if slug and (slug in text_lower or slug in text_lower.split()):
                    g_score += score
                elif name and (name in text_lower or name in text_lower.split()):
                    g_score += score
            if g_score > 0.0:
                graph_scored_memories.append((m, g_score))

        graph_scored_memories.sort(key=lambda x: x[1], reverse=True)

        # --------------------------------------------------------------------
        # 6. Branch 4: Active/Emerging Intent Hypotheses & World Claims
        # --------------------------------------------------------------------
        try:
            raw_intents = self.store.list_intent_hypotheses(
                statuses=["confirmed", "active", "emerging"],
                max_privacy_tier=req.max_privacy_tier,
                limit=50,
            )
        except Exception:
            raw_intents = []

        # Temporal filter on hypotheses
        if req.as_of is not None:
            raw_intents = [
                it for it in raw_intents
                if _dt_le(it.first_observed_at, req.as_of)
            ]

        # Rank hypotheses by whole-word token overlap + seed entity boost
        meaningful_tokens = _extract_meaningful_tokens(req.query)
        matched_intents: list[tuple[Any, float]] = []
        for it in raw_intents:
            it_text = f"{it.title} {it.latent_goal} {' '.join(it.related_entities)}".lower()
            it_tokens = set(re.findall(r"\b[\w\-]+\b", it_text))
            overlap = len(meaningful_tokens & it_tokens)
            entity_boost = sum(1 for e in it.related_entities if e.lower() in seed_slugs)
            if meaningful_tokens:
                if overlap > 0 or entity_boost > 0:
                    score = (overlap + 2.0 * entity_boost) * float(it.confidence)
                    matched_intents.append((it, score))
            else:
                score = float(it.confidence)
                matched_intents.append((it, score))

        matched_intents.sort(key=lambda x: (x[1], x[0].last_observed_at), reverse=True)
        active_hypotheses = [
            {
                "id": str(it.id),
                "title": it.title,
                "latent_goal": it.latent_goal,
                "status": it.status,
                "confidence": float(it.confidence),
                "supporting_evidence": it.supporting_evidence,
                "contradictory_evidence": it.contradictory_evidence,
                "privacy_tier": it.privacy_tier,
                "related_entities": it.related_entities,
            }
            for it, _ in matched_intents[: req.top_k]
        ]

        # External world claims
        try:
            raw_claims = self.store.search_world_claims(
                req.query,
                query_embedding=query_embedding,
                limit=req.top_k,
                as_of=req.as_of,
            )
        except Exception:
            raw_claims = []

        world_claims = [
            {
                "id": str(c.id),
                "claim_text": c.claim_text,
                "verification_status": c.verification_status,
                "confidence": float(c.confidence),
                "source_url": c.source_url,
                "source_publication_date": (
                    c.source_publication_date.isoformat() if c.source_publication_date else None
                ),
                "observed_timestamp": (
                    c.observed_timestamp.isoformat() if c.observed_timestamp else None
                ),
            }
            for c in raw_claims[: req.top_k]
        ]

        # --------------------------------------------------------------------
        # 7. Reciprocal Rank Fusion (RRF: 1.0 / (60 + rank))
        # --------------------------------------------------------------------
        k_rrf = 60.0
        rrf_scores: dict[UUID, float] = {mid: 0.0 for mid in all_candidate_memories}

        for rank, (m, _) in enumerate(vector_matches, start=1):
            rrf_scores[m.id] = rrf_scores.get(m.id, 0.0) + 1.0 / (k_rrf + rank)

        for rank, (m, _) in enumerate(fts_matches, start=1):
            rrf_scores[m.id] = rrf_scores.get(m.id, 0.0) + 1.0 / (k_rrf + rank)

        for rank, (m, _) in enumerate(graph_scored_memories, start=1):
            rrf_scores[m.id] = rrf_scores.get(m.id, 0.0) + 1.0 / (k_rrf + rank)

        # Sort candidate memories strictly by fused RRF score descending
        sorted_mems = sorted(
            all_candidate_memories.values(),
            key=lambda m: rrf_scores.get(m.id, 0.0),
            reverse=True,
        )

        confirmed_facts: list[str] = []
        for m in sorted_mems:
            if rrf_scores.get(m.id, 0.0) > 0.0:
                confirmed_facts.append(m.summary)
                if len(confirmed_facts) >= req.top_k:
                    break

        # If budget remains, append non-speculative graph relational facts
        if len(confirmed_facts) < req.top_k and pagerank_results:
            for pr in pagerank_results:
                for f in pr.get("facts", []):
                    if f not in confirmed_facts:
                        confirmed_facts.append(f)
                        if len(confirmed_facts) >= req.top_k:
                            break
                if len(confirmed_facts) >= req.top_k:
                    break

        # --------------------------------------------------------------------
        # 8. Privacy-Tier Isolation for Briefs & Procedural Skills
        # --------------------------------------------------------------------
        if req.max_privacy_tier == "local_only":
            l0_path = self.brief_compiler.briefs_dir / "L0_identity.md"
            if l0_path.is_file():
                l0_brief = l0_path.read_text(encoding="utf-8")
            else:
                l0_brief = self.brief_compiler.render_l0(max_privacy_tier="local_only")

            l1_path = self.brief_compiler.briefs_dir / "L1_active_state.md"
            if l1_path.is_file():
                l1_brief = l1_path.read_text(encoding="utf-8")
            else:
                l1_brief = self.brief_compiler.render_l1(max_privacy_tier="local_only")
        else:
            # CRITICAL: NEVER return disk files containing local_only data!
            # Render dynamically bounded briefs strictly within allowed tiers + scrub secrets
            l0_brief = self.brief_compiler.render_l0(max_privacy_tier=req.max_privacy_tier)
            l1_brief = self.brief_compiler.render_l1(max_privacy_tier=req.max_privacy_tier)

        # Procedural skills filtering
        procedural_skills: list[dict[str, Any]] = []
        q_lower = req.query.lower()

        for skill_file in sorted(self.brief_compiler.skills_dir.glob("*.md")):
            try:
                content = skill_file.read_text(encoding="utf-8")
                metadata, body = _parse_yaml_frontmatter(content)
                skill_tier = metadata.get("privacy_tier", "local_only")
                if skill_tier not in allowed_tiers:
                    continue

                triggers = [str(tr).strip().lower() for tr in (metadata.get("triggers") or []) if str(tr).strip()]
                skill_name = metadata.get("name", skill_file.stem)
                skill_slug = metadata.get("slug", skill_file.stem)

                # Check query relevance using exact phrase or whole-word token matching (no substring false positives)
                matches = False
                if not triggers:
                    matches = True
                else:
                    for tr in triggers:
                        # 1. Exact phrase / word-boundary match of trigger in query
                        if re.search(r"\b" + re.escape(tr) + r"\b", q_lower):
                            matches = True
                            break
                        # 2. Whole-word token intersection (excluding stopwords)
                        tr_tokens = _extract_meaningful_tokens(tr)
                        if tr_tokens and (tr_tokens & meaningful_tokens):
                            matches = True
                            break
                    if not matches:
                        # Check whole-word match on skill slug or name
                        if re.search(r"\b" + re.escape(skill_slug.lower()) + r"\b", q_lower) or (
                            _extract_meaningful_tokens(skill_name) & meaningful_tokens
                        ):
                            matches = True

                if matches:
                    guidance = body.strip()
                    if req.max_privacy_tier != "local_only":
                        guidance = scrub_secrets(guidance)
                    procedural_skills.append({
                        "name": skill_name,
                        "slug": skill_slug,
                        "privacy_tier": skill_tier,
                        "triggers": metadata.get("triggers", []),
                        "guidance": guidance,
                        "body": guidance,
                    })
                    if len(procedural_skills) >= req.top_k:
                        break
            except Exception:
                pass

        # --------------------------------------------------------------------
        # 8. Recent Events (Hot recall across consolidated + unconsolidated)
        # --------------------------------------------------------------------
        browser_cue = bool(
            re.search(
                r"\b(?:brows\w*|history|website\w*|site\w*|tab\w*|chrome|search\w*|visited|article\w*|page\w*|url\w*)\b",
                q_lower,
            )
        )
        chat_cue = bool(
            re.search(
                r"\b(?:conversation\w*|chat\w*|talk\w*|discussed|asked|said|told|earlier|previous|last\s+time|past)\b",
                q_lower,
            )
        )
        temporal_meta_query = browser_cue or chat_cue or bool(
            re.search(r"\b(?:recent\w*|today|yesterday|lately|what\s+was\s+i|what\s+did\s+i)\b", q_lower)
        )

        preferred_sources: list[str] | None = None
        if browser_cue and not chat_cue:
            preferred_sources = ["browser_visit", "browser_search"]
        elif chat_cue and not browser_cue:
            preferred_sources = ["tori_turn", "tori_prompt", "ai_chat", "mcp"]

        all_recent: list[Any] = []
        try:
            all_recent = self.store.list_recent_events(
                max_privacy_tier=req.max_privacy_tier,
                sources=preferred_sources,
                limit=200,
            )
        except Exception:
            all_recent = []

        if not all_recent and preferred_sources is not None:
            try:
                all_recent = self.store.list_recent_events(
                    max_privacy_tier=req.max_privacy_tier,
                    limit=200,
                )
            except Exception:
                all_recent = []

        if not all_recent:
            for tier in ("local_only", "sanitized_cloud", "public"):
                if tier not in allowed_tiers:
                    continue
                try:
                    all_recent.extend(self.store.list_unconsolidated_events(tier, limit=200))
                except Exception:
                    pass

        high_signal_sources = {
            "tori_turn",
            "tori_prompt",
            "browser_visit",
            "browser_search",
            "ai_chat",
            "mcp",
            "tori",
            "browser",
            "clipboard",
        }
        recent_event_candidates: list[tuple[tuple[int, int, float], dict[str, Any]]] = []
        fallback_recency_candidates: list[tuple[tuple[int, float], dict[str, Any]]] = []

        for ev in all_recent:
            if req.as_of is not None and not _dt_le(ev.timestamp, req.as_of):
                continue
            combined = f"{ev.domain_or_app} {ev.title} {ev.content_text}".strip()
            if not combined:
                continue
            ev_tokens = _extract_meaningful_tokens(combined)
            overlap = len(ev_tokens & meaningful_tokens) if meaningful_tokens else 0
            snippet = (ev.content_text or ev.title or ev.domain_or_app or "").strip()
            if len(snippet) > 280:
                snippet = snippet[:277].rstrip() + "..."
            title = (ev.title or ev.domain_or_app or ev.source or "").strip()
            if req.max_privacy_tier != "local_only":
                snippet = scrub_secrets(snippet)
                title = scrub_secrets(title)
            source_boost = 1 if ev.source in high_signal_sources else 0
            record_dict = {
                "id": str(ev.id),
                "source": ev.source,
                "event_type": ev.event_type,
                "domain_or_app": ev.domain_or_app,
                "privacy_tier": ev.privacy_tier,
                "timestamp": ev.timestamp.isoformat(),
                "title": title,
                "snippet": snippet,
            }
            if not meaningful_tokens or overlap > 0:
                recent_event_candidates.append(((overlap, source_boost, ev.timestamp.timestamp()), record_dict))
            elif temporal_meta_query:
                fallback_recency_candidates.append(((source_boost, ev.timestamp.timestamp()), record_dict))

        recent_event_candidates.sort(key=lambda item: item[0], reverse=True)
        recent_events = [item[1] for item in recent_event_candidates[: min(req.top_k, 5)]]
        if len(recent_events) < min(req.top_k, 5) and fallback_recency_candidates:
            seen_ids = {item["id"] for item in recent_events}
            fallback_recency_candidates.sort(key=lambda item: item[0], reverse=True)
            for _, item in fallback_recency_candidates:
                if item["id"] in seen_ids:
                    continue
                recent_events.append(item)
                seen_ids.add(item["id"])
                if len(recent_events) >= min(req.top_k, 5):
                    break

        return RetrieveResponse(
            query=req.query,
            l0_brief=l0_brief,
            l1_brief=l1_brief,
            confirmed_facts=confirmed_facts[: req.top_k],
            active_hypotheses=active_hypotheses[: req.top_k],
            world_claims=world_claims[: req.top_k],
            procedural_skills=procedural_skills[: req.top_k],
            recent_events=recent_events,
        )

    def ask(
        self,
        query: str,
        max_privacy_tier: PrivacyTier = "local_only",
        as_of: datetime | None = None,
    ) -> dict[str, Any]:
        """Synthesizes grounded natural language answer from hybrid retrieval context via ModelGateway."""
        if max_privacy_tier not in VALID_PRIVACY_TIERS:
            raise ValueError(f"Invalid or unrecognized max_privacy_tier: {max_privacy_tier!r}")

        req = RetrieveRequest(query=query, max_privacy_tier=max_privacy_tier, as_of=as_of)
        ctx = self.retrieve(req)

        # Build grounded prompt cleanly delineating facts vs hypotheses
        prompt_parts: list[str] = [
            f"User Query: {query}\n",
            "=== Retrieved Personal Context ===",
        ]

        if ctx.l0_brief:
            prompt_parts.append(f"--- Core Identity & Constraints (L0) ---\n{ctx.l0_brief}")
        if ctx.l1_brief:
            prompt_parts.append(f"--- Active State (L1) ---\n{ctx.l1_brief}")

        if ctx.confirmed_facts:
            prompt_parts.append("--- Confirmed Facts ---")
            for f in ctx.confirmed_facts:
                prompt_parts.append(f"- {f}")

        if ctx.active_hypotheses:
            prompt_parts.append("--- Active Hypotheses (Unconfirmed probabilistic goals) ---")
            for h in ctx.active_hypotheses:
                prompt_parts.append(
                    f"- [{h['status'].upper()}] {h['title']} (confidence: {h['confidence']:.2f}): {h['latent_goal']}"
                )

        if ctx.world_claims:
            prompt_parts.append("--- External World Claims ---")
            for c in ctx.world_claims:
                prompt_parts.append(f"- [{c['verification_status']}] {c['claim_text']}")

        if ctx.procedural_skills:
            prompt_parts.append("--- Procedural Guidance ---")
            for s in ctx.procedural_skills:
                prompt_parts.append(f"- {s['name']}: {s.get('guidance', '')}")

        if ctx.recent_events:
            prompt_parts.append("--- Recent Unconsolidated Observations ---")
            for ev in ctx.recent_events:
                label = ev.get("title") or ev.get("source", "event")
                snippet = ev.get("snippet", "")
                if snippet and snippet != label:
                    prompt_parts.append(f"- [{ev.get('source', 'event')}] {label}: {snippet}")
                else:
                    prompt_parts.append(f"- [{ev.get('source', 'event')}] {label}")

        prompt_parts.append(
            "\nPlease answer the user's query truthfully using strictly the context provided above. "
            "Clearly distinguish between Confirmed Facts and unconfirmed Active Hypotheses. "
            "Do not state unconfirmed hypotheses as facts."
        )

        grounded_prompt = "\n\n".join(prompt_parts)
        answer = self.gateway.complete_text(
            prompt=grounded_prompt,
            privacy_tier=max_privacy_tier,
            system="You are a personal intelligence assistant grounded strictly in verified user memory.",
        )

        return {
            "query": query,
            "answer": answer,
            "context": ctx.model_dump(),
        }
