-- PIME Brain Database Initialization Schema
-- Backed by PostgreSQL 16 + pgvector

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 1. Sources (registered event collectors/surfaces)
CREATE TABLE IF NOT EXISTS sources (
    source VARCHAR(64) PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Source Permissions & Policies
CREATE TABLE IF NOT EXISTS source_permissions (
    source VARCHAR(64) PRIMARY KEY REFERENCES sources(source) ON DELETE CASCADE,
    allowed BOOLEAN NOT NULL DEFAULT TRUE,
    paused BOOLEAN NOT NULL DEFAULT FALSE,
    default_privacy_tier VARCHAR(32) NOT NULL DEFAULT 'local_only'
        CHECK (default_privacy_tier IN ('local_only', 'sanitized_cloud', 'public')),
    retention_days INT NOT NULL DEFAULT 90,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Events (immutable raw observations)
CREATE TABLE IF NOT EXISTS events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source VARCHAR(64) NOT NULL,
    event_type VARCHAR(64) NOT NULL,
    timestamp TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    dedupe_hash VARCHAR(64) NOT NULL UNIQUE,
    privacy_tier VARCHAR(32) NOT NULL DEFAULT 'local_only'
        CHECK (privacy_tier IN ('local_only', 'sanitized_cloud', 'public')),
    domain_or_app VARCHAR(255) NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    content_text TEXT NOT NULL DEFAULT '',
    consolidated_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp);
CREATE INDEX IF NOT EXISTS idx_events_privacy_tier ON events(privacy_tier);
CREATE INDEX IF NOT EXISTS idx_events_consolidated_at ON events(consolidated_at);
CREATE INDEX IF NOT EXISTS idx_events_domain_or_app ON events(domain_or_app);

-- 4. Memories (consolidated cognitive planes)
CREATE TABLE IF NOT EXISTS memories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    plane VARCHAR(32) NOT NULL DEFAULT 'semantic',
    privacy_tier VARCHAR(32) NOT NULL DEFAULT 'local_only'
        CHECK (privacy_tier IN ('local_only', 'sanitized_cloud', 'public')),
    summary TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    embedding vector(768),
    embedding_model VARCHAR(64) NOT NULL DEFAULT 'nomic-embed-text',
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, coalesce(summary, '') || ' ' || coalesce(detail, ''))) STORED,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_by UUID REFERENCES memories(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_memories_tsv ON memories USING gin(tsv);
CREATE INDEX IF NOT EXISTS idx_memories_embedding ON memories USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_memories_privacy_tier ON memories(privacy_tier);
CREATE INDEX IF NOT EXISTS idx_memories_status ON memories(status);

-- 5. Memory Evidence (provenance tracing memory back to raw events)
CREATE TABLE IF NOT EXISTS memory_evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_id UUID NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    event_id UUID NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    relation VARCHAR(32) NOT NULL DEFAULT 'supports',
    weight DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_memory_evidence UNIQUE (memory_id, event_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_memory_id ON memory_evidence(memory_id);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_event_id ON memory_evidence(event_id);

-- 6. Intent Hypotheses (latent user goals with supporting/contradictory evidence)
CREATE TABLE IF NOT EXISTS intent_hypotheses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title VARCHAR(255) NOT NULL,
    latent_goal TEXT NOT NULL,
    privacy_tier VARCHAR(32) NOT NULL DEFAULT 'local_only'
        CHECK (privacy_tier IN ('local_only', 'sanitized_cloud', 'public')),
    status VARCHAR(32) NOT NULL DEFAULT 'emerging',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    supporting_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    contradictory_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    related_entities TEXT[] NOT NULL DEFAULT '{}'::text[],
    first_observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reassessment_date TIMESTAMPTZ,
    user_feedback_note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_intent_hypotheses_status ON intent_hypotheses(status);
CREATE INDEX IF NOT EXISTS idx_intent_hypotheses_privacy_tier ON intent_hypotheses(privacy_tier);

-- 7. Open Loops (scheduled external research / watch triggers)
CREATE TABLE IF NOT EXISTS open_loops (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    intent_id UUID REFERENCES intent_hypotheses(id) ON DELETE SET NULL,
    watch_type VARCHAR(32) NOT NULL DEFAULT 'web_search',
    sanitized_query_or_url TEXT NOT NULL,
    match_criteria TEXT NOT NULL DEFAULT '',
    cadence_hours INT NOT NULL DEFAULT 24,
    last_checked_at TIMESTAMPTZ,
    next_check_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_content_hash VARCHAR(64) NOT NULL DEFAULT '',
    quiet_cooldown_until TIMESTAMPTZ,
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_open_loops_status_next_check ON open_loops(status, next_check_at);

-- 8. World Claims (external facts / policy rules discovered)
CREATE TABLE IF NOT EXISTS world_claims (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_text TEXT NOT NULL,
    verification_status VARCHAR(32) NOT NULL DEFAULT 'unverified',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    source_url TEXT NOT NULL DEFAULT '',
    source_publication_date TIMESTAMPTZ,
    observed_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    embedding vector(768),
    embedding_model VARCHAR(64) NOT NULL DEFAULT 'nomic-embed-text',
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, coalesce(claim_text, ''))) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_world_claims_tsv ON world_claims USING gin(tsv);
CREATE INDEX IF NOT EXISTS idx_world_claims_embedding ON world_claims USING hnsw (embedding vector_cosine_ops);

-- 9. Claim Evidence (links world claims to events or external documents)
CREATE TABLE IF NOT EXISTS claim_evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_id UUID NOT NULL REFERENCES world_claims(id) ON DELETE CASCADE,
    event_id UUID REFERENCES events(id) ON DELETE SET NULL,
    evidence_text TEXT NOT NULL DEFAULT '',
    relation VARCHAR(32) NOT NULL DEFAULT 'supports',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_claim_evidence_claim_id ON claim_evidence(claim_id);

-- 10. Learning Topics (user concept mastery & learning tracking)
CREATE TABLE IF NOT EXISTS learning_topics (
    topic_slug VARCHAR(128) PRIMARY KEY,
    concept_name VARCHAR(255) NOT NULL,
    mastery_estimate DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    demonstrated_signals JSONB NOT NULL DEFAULT '[]'::jsonb,
    gaps JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_practiced_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 11. Notifications (proactive watch matches for client surfaces)
CREATE TABLE IF NOT EXISTS notifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    open_loop_id UUID REFERENCES open_loops(id) ON DELETE SET NULL,
    intent_id UUID REFERENCES intent_hypotheses(id) ON DELETE SET NULL,
    title VARCHAR(255) NOT NULL,
    summary TEXT NOT NULL,
    evidence_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
    status VARCHAR(32) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    acted_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_notifications_status ON notifications(status);

-- 12. Action Proposals (ALLOW / ASK / DENY governance ledger)
CREATE TABLE IF NOT EXISTS action_proposals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    action_type VARCHAR(64) NOT NULL,
    source_trusted BOOLEAN NOT NULL DEFAULT TRUE,
    target_scope VARCHAR(255) NOT NULL DEFAULT '',
    classification VARCHAR(16) NOT NULL DEFAULT 'ASK',
    policy_rule_reason TEXT NOT NULL DEFAULT '',
    client_target VARCHAR(32) NOT NULL DEFAULT 'internal',
    status VARCHAR(32) NOT NULL DEFAULT 'pending_approval',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_action_proposals_status ON action_proposals(status);

-- 13. Audit Logs (system execution trace)
CREATE TABLE IF NOT EXISTS audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    action_proposal_id UUID REFERENCES action_proposals(id) ON DELETE SET NULL,
    actor VARCHAR(64) NOT NULL DEFAULT 'system',
    action VARCHAR(64) NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at ON audit_logs(created_at);
