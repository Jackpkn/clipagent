"""Canonical PostgreSQL memory store for PIME Brain."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import threading
from typing import Any, Callable, Generator
from uuid import UUID, uuid4

try:
    import psycopg
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]
    Jsonb = None  # type: ignore[assignment]

from pime_brain.config import BrainConfig, PrivacyTier
from pime_brain.graph import allowed_tiers_for
from pime_brain.models import (
    ActionProposal,
    ActionProposalStatus,
    EventIn,
    EventRecord,
    IntentHypothesis,
    MemoryRecord,
    NotificationOut,
    OpenLoop,
    WorldClaim,
)
from pime_brain.scrubber import (
    compute_dedupe_hash,
    resolve_privacy_tier,
    scrub_payload,
    scrub_secrets,
)


class PostgresMemoryStore:
    """Canonical PostgreSQL storage engine for raw events and domain models."""

    def __init__(
        self,
        config: BrainConfig,
        connection_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.config = config
        self._connection_factory = connection_factory
        self._local = threading.local()

    @contextmanager
    def get_connection(self) -> Generator[Any, None, None]:
        """Provides a database connection within a transactional context."""
        if self._connection_factory is not None:
            conn = self._connection_factory()
            if hasattr(conn, "__enter__") and hasattr(conn, "__exit__"):
                with conn as active_conn:
                    yield active_conn
            else:
                yield conn
            return

        if psycopg is None:
            raise RuntimeError("psycopg is required to connect to PostgreSQL")

        conn = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            conn = psycopg.connect(self.config.postgres_dsn)
            try:
                import pgvector.psycopg

                pgvector.psycopg.register_vector(conn)
            except Exception:
                pass
            self._local.conn = conn

        with conn.transaction():
            yield conn

    def close(self) -> None:
        """Closes any active thread-local persistent connection."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                if not conn.closed:
                    conn.close()
            except Exception:
                pass
            self._local.conn = None

    def ensure_schema(self) -> None:
        """Bootstraps database schema from infra/init.sql."""
        sql_path = None
        for parent in Path(__file__).resolve().parents:
            candidate = parent / "infra" / "init.sql"
            if candidate.is_file():
                sql_path = candidate
                break

        if sql_path is None:
            cwd_candidate = Path.cwd() / "infra" / "init.sql"
            if cwd_candidate.is_file():
                sql_path = cwd_candidate

        if sql_path is None:
            raise FileNotFoundError("infra/init.sql could not be located")

        sql_script = sql_path.read_text(encoding="utf-8")
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_script)

    def upsert_source_permission(
        self,
        source: str,
        allowed: bool = True,
        paused: bool = False,
        default_privacy_tier: PrivacyTier = "local_only",
        retention_days: int = 90,
        description: str = "",
    ) -> None:
        """Configures ingestion permissions and policies for an event source."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sources (source, description)
                    VALUES (%s, %s)
                    ON CONFLICT (source) DO NOTHING;
                    """,
                    (source, description),
                )
                cur.execute(
                    """
                    INSERT INTO source_permissions (
                        source, allowed, paused, default_privacy_tier, retention_days, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (source) DO UPDATE SET
                        allowed = EXCLUDED.allowed,
                        paused = EXCLUDED.paused,
                        default_privacy_tier = EXCLUDED.default_privacy_tier,
                        retention_days = EXCLUDED.retention_days,
                        updated_at = NOW();
                    """,
                    (source, allowed, paused, default_privacy_tier, retention_days),
                )

    def ingest_event(self, event: EventIn) -> tuple[EventRecord, bool]:
        """Ingests raw event, scrubs secrets, resolves privacy tier, and enforces dedupe idempotency."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT allowed, paused, default_privacy_tier, retention_days
                    FROM source_permissions
                    WHERE source = %s;
                    """,
                    (event.source,),
                )
                perm_row = cur.fetchone()

                if perm_row is not None:
                    allowed, paused, default_tier, _ = perm_row
                else:
                    allowed, paused, default_tier = True, False, None

                resolved_tier = resolve_privacy_tier(event, default_tier)
                scrubbed_title = scrub_secrets(event.title)
                scrubbed_content = scrub_secrets(event.content_text)
                scrubbed_payload = scrub_payload(event.raw_payload)

                scrubbed_event_in = event.model_copy(
                    update={
                        "title": scrubbed_title,
                        "content_text": scrubbed_content,
                        "raw_payload": scrubbed_payload,
                        "privacy_tier": resolved_tier,
                    }
                )
                dedupe_hash = compute_dedupe_hash(scrubbed_event_in)

                if not allowed or paused:
                    stub = EventRecord(
                        id=uuid4(),
                        source=event.source,
                        event_type=event.event_type,
                        timestamp=event.timestamp,
                        ingested_at=datetime.now(timezone.utc),
                        dedupe_hash=dedupe_hash,
                        privacy_tier=resolved_tier,
                        domain_or_app=event.domain_or_app,
                        title=scrubbed_title,
                        raw_payload=scrubbed_payload,
                        content_text=scrubbed_content,
                        consolidated_at=None,
                    )
                    return stub, False

                event_id = uuid4()
                now_utc = datetime.now(timezone.utc)
                payload_param = (
                    Jsonb(scrubbed_payload)
                    if Jsonb is not None
                    else json.dumps(scrubbed_payload)
                )

                cur.execute(
                    """
                    INSERT INTO events (
                        id, source, event_type, timestamp, ingested_at, dedupe_hash,
                        privacy_tier, domain_or_app, title, raw_payload, content_text
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (dedupe_hash) DO NOTHING
                    RETURNING id, ingested_at;
                    """,
                    (
                        str(event_id),
                        event.source,
                        event.event_type,
                        event.timestamp,
                        now_utc,
                        dedupe_hash,
                        resolved_tier,
                        event.domain_or_app,
                        scrubbed_title,
                        payload_param,
                        scrubbed_content,
                    ),
                )
                inserted = cur.fetchone()
                if inserted is not None:
                    rec_id = inserted[0] if isinstance(inserted[0], UUID) else UUID(str(inserted[0]))
                    ingested_at = inserted[1]
                    record = EventRecord(
                        id=rec_id,
                        source=event.source,
                        event_type=event.event_type,
                        timestamp=event.timestamp,
                        ingested_at=ingested_at,
                        dedupe_hash=dedupe_hash,
                        privacy_tier=resolved_tier,
                        domain_or_app=event.domain_or_app,
                        title=scrubbed_title,
                        raw_payload=scrubbed_payload,
                        content_text=scrubbed_content,
                        consolidated_at=None,
                    )
                    return record, True

                cur.execute(
                    """
                    SELECT id, source, event_type, timestamp, ingested_at, dedupe_hash,
                           privacy_tier, domain_or_app, title, raw_payload, content_text, consolidated_at
                    FROM events
                    WHERE dedupe_hash = %s;
                    """,
                    (dedupe_hash,),
                )
                existing_row = cur.fetchone()
                if existing_row is not None:
                    return self._row_to_event_record(existing_row), False

                fallback = EventRecord(
                    id=event_id,
                    source=event.source,
                    event_type=event.event_type,
                    timestamp=event.timestamp,
                    ingested_at=now_utc,
                    dedupe_hash=dedupe_hash,
                    privacy_tier=resolved_tier,
                    domain_or_app=event.domain_or_app,
                    title=scrubbed_title,
                    raw_payload=scrubbed_payload,
                    content_text=scrubbed_content,
                    consolidated_at=None,
                )
                return fallback, False

    def list_unconsolidated_events(
        self,
        tier: PrivacyTier,
        limit: int = 100,
    ) -> list[EventRecord]:
        """Returns unconsolidated events for a privacy tier ordered by timestamp ascending."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, source, event_type, timestamp, ingested_at, dedupe_hash,
                           privacy_tier, domain_or_app, title, raw_payload, content_text, consolidated_at
                    FROM events
                    WHERE consolidated_at IS NULL AND privacy_tier = %s
                    ORDER BY timestamp ASC, ingested_at ASC
                    LIMIT %s;
                    """,
                    (tier, limit),
                )
                rows = cur.fetchall()
                return [self._row_to_event_record(row) for row in rows]

    def list_recent_events(
        self,
        *,
        max_privacy_tier: PrivacyTier = "local_only",
        sources: list[str] | None = None,
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[EventRecord]:
        """Returns recent events (both consolidated and unconsolidated) ordered newest-first."""
        allowed = sorted(allowed_tiers_for(max_privacy_tier))
        clauses = ["privacy_tier = ANY(%s)"]
        params: list[Any] = [allowed]
        if sources:
            clauses.append("source = ANY(%s)")
            params.append([str(s) for s in sources])
        if since is not None:
            clauses.append("timestamp >= %s")
            params.append(since)
        params.append(int(limit))
        where_sql = " AND ".join(clauses)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT id, source, event_type, timestamp, ingested_at, dedupe_hash,
                           privacy_tier, domain_or_app, title, raw_payload, content_text, consolidated_at
                    FROM events
                    WHERE {where_sql}
                    ORDER BY timestamp DESC, ingested_at DESC
                    LIMIT %s;
                    """,
                    tuple(params),
                )
                rows = cur.fetchall()
                return [self._row_to_event_record(row) for row in rows]

    def mark_events_consolidated(self, event_ids: list[str | UUID]) -> None:
        """Marks specified event IDs as consolidated."""
        if not event_ids:
            return

        ids_as_str = [str(eid) for eid in event_ids]
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE events
                    SET consolidated_at = NOW()
                    WHERE id = ANY(%s) AND consolidated_at IS NULL;
                    """,
                    (ids_as_str,),
                )

    # ========================================================================
    # Task 5 Domain CRUD: Memories & Provenance Evidence
    # ========================================================================

    def insert_memory(
        self,
        memory: MemoryRecord,
        evidence_event_ids: list[UUID | str] = (),
    ) -> MemoryRecord:
        """Inserts or updates a MemoryRecord and its supporting evidence provenance."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                emb_param = (
                    f"[{','.join(str(float(x)) for x in memory.embedding)}]"
                    if memory.embedding is not None
                    else None
                )
                cur.execute(
                    """
                    INSERT INTO memories (
                        id, plane, privacy_tier, summary, detail, status, confidence,
                        embedding, embedding_model, first_seen_at, last_seen_at, superseded_by,
                        created_at, updated_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW()
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        plane = EXCLUDED.plane,
                        privacy_tier = EXCLUDED.privacy_tier,
                        summary = EXCLUDED.summary,
                        detail = EXCLUDED.detail,
                        status = EXCLUDED.status,
                        confidence = EXCLUDED.confidence,
                        embedding = EXCLUDED.embedding,
                        embedding_model = EXCLUDED.embedding_model,
                        last_seen_at = EXCLUDED.last_seen_at,
                        superseded_by = EXCLUDED.superseded_by,
                        updated_at = NOW();
                    """,
                    (
                        str(memory.id),
                        memory.plane,
                        memory.privacy_tier,
                        memory.summary,
                        memory.detail,
                        memory.status,
                        float(memory.confidence),
                        emb_param,
                        memory.embedding_model,
                        memory.first_seen_at,
                        memory.last_seen_at,
                        str(memory.superseded_by) if memory.superseded_by else None,
                    ),
                )
                for eid in evidence_event_ids:
                    cur.execute(
                        """
                        INSERT INTO memory_evidence (
                            id, memory_id, event_id, relation, weight, created_at
                        )
                        VALUES (
                            %s, %s, %s, 'supports', 1.0, NOW()
                        )
                        ON CONFLICT (memory_id, event_id, relation) DO NOTHING;
                        """,
                        (str(uuid4()), str(memory.id), str(eid)),
                    )
        return memory

    def supersede_memory(
        self,
        old_memory_id: UUID | str,
        new_memory: MemoryRecord,
        evidence_event_ids: list[UUID | str] = (),
    ) -> MemoryRecord:
        """Marks old_memory_id as outdated and superseded_by new_memory.id, inserting new_memory."""
        saved_new = self.insert_memory(new_memory, evidence_event_ids)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE memories
                    SET status = 'outdated',
                        superseded_by = %s,
                        updated_at = NOW()
                    WHERE id = %s;
                    """,
                    (str(saved_new.id), str(old_memory_id)),
                )
        return saved_new

    def list_memories(
        self,
        *,
        max_privacy_tier: PrivacyTier = "local_only",
        status: str | None = "active",
        plane: str | None = None,
        limit: int = 100,
    ) -> list[MemoryRecord]:
        """Lists memories respecting privacy tier boundary, status, and plane filters."""
        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))
        query = [
            """
            SELECT id, plane, privacy_tier, summary, detail, status, confidence,
                   embedding, embedding_model, first_seen_at, last_seen_at, superseded_by
            FROM memories
            WHERE privacy_tier = ANY(%s)
            """
        ]
        params: list[Any] = [allowed_tiers]

        if status is not None:
            query.append("AND status = %s")
            params.append(status)

        if plane is not None:
            query.append("AND plane = %s")
            params.append(plane)

        query.append("ORDER BY last_seen_at DESC, created_at DESC LIMIT %s;")
        params.append(limit)

        sql = " ".join(query)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                return [self._row_to_memory_record(row) for row in rows]

    def search_memories_vector(
        self,
        query_embedding: list[float],
        *,
        max_privacy_tier: PrivacyTier = "local_only",
        limit: int = 20,
        status: str | None = "active",
        as_of: datetime | None = None,
    ) -> list[tuple[MemoryRecord, float]]:
        """Searches memories using cosine similarity over pgvector embeddings."""
        if not query_embedding:
            return []
        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))
        emb_param = f"[{','.join(str(float(x)) for x in query_embedding)}]"
        query = [
            """
            SELECT id, plane, privacy_tier, summary, detail, status, confidence,
                   embedding, embedding_model, first_seen_at, last_seen_at, superseded_by,
                   (1.0 - (embedding <=> %s::vector)) AS score
            FROM memories
            WHERE privacy_tier = ANY(%s)
              AND embedding IS NOT NULL
            """
        ]
        params: list[Any] = [emb_param, allowed_tiers]
        if status is not None:
            query.append("AND status = %s")
            params.append(status)
        if as_of is not None:
            query.append("AND first_seen_at <= %s")
            params.append(as_of)

        query.append("ORDER BY embedding <=> %s::vector ASC LIMIT %s;")
        params.append(emb_param)
        params.append(limit)

        sql = " ".join(query)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                return [(self._row_to_memory_record(row[:12]), float(row[12])) for row in rows]

    def search_memories_fts(
        self,
        query: str,
        *,
        max_privacy_tier: PrivacyTier = "local_only",
        limit: int = 20,
        status: str | None = "active",
        as_of: datetime | None = None,
    ) -> list[tuple[MemoryRecord, float]]:
        """Searches memories using Postgres full-text search ts_rank and plainto_tsquery."""
        if not query or not query.strip():
            return []
        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))
        sql_parts = [
            """
            SELECT id, plane, privacy_tier, summary, detail, status, confidence,
                   embedding, embedding_model, first_seen_at, last_seen_at, superseded_by,
                   ts_rank(tsv, plainto_tsquery('english', %s)) AS score
            FROM memories
            WHERE privacy_tier = ANY(%s)
              AND tsv @@ plainto_tsquery('english', %s)
            """
        ]
        params: list[Any] = [query, allowed_tiers, query]
        if status is not None:
            sql_parts.append("AND status = %s")
            params.append(status)
        if as_of is not None:
            sql_parts.append("AND first_seen_at <= %s")
            params.append(as_of)

        sql_parts.append("ORDER BY score DESC LIMIT %s;")
        params.append(limit)

        sql = " ".join(sql_parts)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                return [(self._row_to_memory_record(row[:12]), float(row[12])) for row in rows]

    # ========================================================================
    # Task 6 Domain CRUD: World Claims
    # ========================================================================

    def insert_world_claim(
        self,
        claim: WorldClaim,
        *,
        evidence_event_id: UUID | str | None = None,
        evidence_text: str = "",
    ) -> WorldClaim:
        """Inserts or updates a WorldClaim and optional claim evidence."""
        emb_param = (
            f"[{','.join(str(float(x)) for x in claim.embedding)}]"
            if claim.embedding is not None
            else None
        )
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO world_claims (
                        id, claim_text, verification_status, confidence, source_url,
                        source_publication_date, observed_timestamp, embedding, embedding_model, created_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        claim_text = EXCLUDED.claim_text,
                        verification_status = EXCLUDED.verification_status,
                        confidence = EXCLUDED.confidence,
                        source_url = EXCLUDED.source_url,
                        source_publication_date = EXCLUDED.source_publication_date,
                        observed_timestamp = EXCLUDED.observed_timestamp,
                        embedding = EXCLUDED.embedding,
                        embedding_model = EXCLUDED.embedding_model;
                    """,
                    (
                        str(claim.id),
                        claim.claim_text,
                        claim.verification_status,
                        float(claim.confidence),
                        claim.source_url,
                        claim.source_publication_date,
                        claim.observed_timestamp,
                        emb_param,
                        claim.embedding_model,
                    ),
                )
                if evidence_event_id is not None or evidence_text:
                    cur.execute(
                        """
                        INSERT INTO claim_evidence (
                            id, claim_id, event_id, evidence_text, relation, created_at
                        )
                        VALUES (
                            %s, %s, %s, %s, 'supports', NOW()
                        );
                        """,
                        (
                            str(uuid4()),
                            str(claim.id),
                            str(evidence_event_id) if evidence_event_id else None,
                            evidence_text,
                        ),
                    )
        return claim

    def search_world_claims(
        self,
        query: str,
        query_embedding: list[float] | None = None,
        *,
        limit: int = 10,
        top_k: int | None = None,
        as_of: datetime | None = None,
        max_privacy_tier: str | None = None,
    ) -> list[WorldClaim]:
        """Searches world claims via vector similarity and/or full-text search."""
        if top_k is not None:
            limit = top_k
        results: list[WorldClaim] = []
        seen_ids: set[UUID] = set()

        # 1. Vector branch if query_embedding is provided
        if query_embedding is not None:
            emb_param = f"[{','.join(str(float(x)) for x in query_embedding)}]"
            query_parts = [
                """
                SELECT id, claim_text, verification_status, confidence, source_url,
                       source_publication_date, observed_timestamp, embedding, embedding_model,
                       (1.0 - (embedding <=> %s::vector)) AS score
                FROM world_claims
                WHERE embedding IS NOT NULL
                """
            ]
            params: list[Any] = [emb_param]
            if as_of is not None:
                query_parts.append("AND observed_timestamp <= %s")
                params.append(as_of)
            query_parts.append("ORDER BY embedding <=> %s::vector ASC LIMIT %s;")
            params.append(emb_param)
            params.append(limit)

            sql = " ".join(query_parts)
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, tuple(params))
                    for row in cur.fetchall():
                        claim = self._row_to_world_claim(row)
                        if claim.id not in seen_ids:
                            seen_ids.add(claim.id)
                            results.append(claim)

        # 2. FTS branch if query is non-empty and budget remains
        if query and query.strip() and len(results) < limit:
            remaining = limit - len(results)
            query_parts = [
                """
                SELECT id, claim_text, verification_status, confidence, source_url,
                       source_publication_date, observed_timestamp, embedding, embedding_model,
                       ts_rank(tsv, plainto_tsquery('english', %s)) AS score
                FROM world_claims
                WHERE tsv @@ plainto_tsquery('english', %s)
                """
            ]
            params = [query, query]
            if as_of is not None:
                query_parts.append("AND observed_timestamp <= %s")
                params.append(as_of)
            query_parts.append("ORDER BY score DESC LIMIT %s;")
            params.append(remaining)

            sql = " ".join(query_parts)
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, tuple(params))
                    for row in cur.fetchall():
                        claim = self._row_to_world_claim(row)
                        if claim.id not in seen_ids:
                            seen_ids.add(claim.id)
                            results.append(claim)

        # 3. Fallback: if both are empty/none, return recent claims
        if not results and query_embedding is None and not (query and query.strip()):
            query_parts = [
                """
                SELECT id, claim_text, verification_status, confidence, source_url,
                       source_publication_date, observed_timestamp, embedding, embedding_model
                FROM world_claims
                """
            ]
            params = []
            if as_of is not None:
                query_parts.append("WHERE observed_timestamp <= %s")
                params.append(as_of)
            query_parts.append("ORDER BY observed_timestamp DESC LIMIT %s;")
            params.append(limit)

            sql = " ".join(query_parts)
            with self.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, tuple(params))
                    for row in cur.fetchall():
                        claim = self._row_to_world_claim(row)
                        if claim.id not in seen_ids:
                            seen_ids.add(claim.id)
                            results.append(claim)

        return results[:limit]

    # ========================================================================
    # Task 5 Domain CRUD: Intent Hypotheses
    # ========================================================================

    def upsert_intent_hypothesis(self, intent: IntentHypothesis) -> IntentHypothesis:
        """Inserts or updates an IntentHypothesis record."""
        sup_json = (
            Jsonb(intent.supporting_evidence)
            if Jsonb is not None
            else json.dumps(intent.supporting_evidence)
        )
        contra_json = (
            Jsonb(intent.contradictory_evidence)
            if Jsonb is not None
            else json.dumps(intent.contradictory_evidence)
        )
        entities = list(intent.related_entities)

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO intent_hypotheses (
                        id, title, latent_goal, privacy_tier, status, confidence,
                        supporting_evidence, contradictory_evidence, related_entities,
                        first_observed_at, last_observed_at, reassessment_date, user_feedback_note,
                        created_at, updated_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW()
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        title = EXCLUDED.title,
                        latent_goal = EXCLUDED.latent_goal,
                        privacy_tier = EXCLUDED.privacy_tier,
                        status = EXCLUDED.status,
                        confidence = EXCLUDED.confidence,
                        supporting_evidence = EXCLUDED.supporting_evidence,
                        contradictory_evidence = EXCLUDED.contradictory_evidence,
                        related_entities = EXCLUDED.related_entities,
                        last_observed_at = EXCLUDED.last_observed_at,
                        reassessment_date = EXCLUDED.reassessment_date,
                        user_feedback_note = EXCLUDED.user_feedback_note,
                        updated_at = NOW();
                    """,
                    (
                        str(intent.id),
                        intent.title,
                        intent.latent_goal,
                        intent.privacy_tier,
                        intent.status,
                        float(intent.confidence),
                        sup_json,
                        contra_json,
                        entities,
                        intent.first_observed_at,
                        intent.last_observed_at,
                        intent.reassessment_date,
                        intent.user_feedback_note,
                    ),
                )
        return intent

    def get_intent_hypothesis(self, intent_id: UUID | str) -> IntentHypothesis | None:
        """Retrieves an IntentHypothesis by ID, or None if not found."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, title, latent_goal, privacy_tier, status, confidence,
                           supporting_evidence, contradictory_evidence, related_entities,
                           first_observed_at, last_observed_at, reassessment_date, user_feedback_note
                    FROM intent_hypotheses
                    WHERE id = %s;
                    """,
                    (str(intent_id),),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                return self._row_to_intent_hypothesis(row)

    def find_intent_by_title(self, title: str) -> IntentHypothesis | None:
        """Finds an IntentHypothesis by case-insensitive title match."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, title, latent_goal, privacy_tier, status, confidence,
                           supporting_evidence, contradictory_evidence, related_entities,
                           first_observed_at, last_observed_at, reassessment_date, user_feedback_note
                    FROM intent_hypotheses
                    WHERE LOWER(title) = LOWER(%s)
                    LIMIT 1;
                    """,
                    (title.strip(),),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                return self._row_to_intent_hypothesis(row)

    def list_intent_hypotheses(
        self,
        *,
        max_privacy_tier: PrivacyTier = "local_only",
        statuses: list[str] | None = None,
        limit: int | None = None,
    ) -> list[IntentHypothesis]:
        """Lists IntentHypotheses filtered by privacy tier and optional statuses."""
        allowed_tiers = list(allowed_tiers_for(max_privacy_tier))
        query = [
            """
            SELECT id, title, latent_goal, privacy_tier, status, confidence,
                   supporting_evidence, contradictory_evidence, related_entities,
                   first_observed_at, last_observed_at, reassessment_date, user_feedback_note
            FROM intent_hypotheses
            WHERE privacy_tier = ANY(%s)
            """
        ]
        params: list[Any] = [allowed_tiers]

        if statuses is not None:
            query.append("AND status = ANY(%s)")
            params.append(list(statuses))

        query.append("ORDER BY confidence DESC, last_observed_at DESC")
        if limit is not None:
            query.append("LIMIT %s")
            params.append(limit)
        query.append(";")
        sql = " ".join(query)

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                return [self._row_to_intent_hypothesis(row) for row in rows]

    # ========================================================================
    # Task 5 Domain CRUD: Open Loops
    # ========================================================================

    def upsert_open_loop(self, open_loop: OpenLoop) -> OpenLoop:
        """Inserts or updates an OpenLoop record."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO open_loops (
                        id, intent_id, watch_type, sanitized_query_or_url, match_criteria,
                        cadence_hours, last_checked_at, next_check_at, last_content_hash,
                        quiet_cooldown_until, status, created_at, updated_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW()
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        intent_id = EXCLUDED.intent_id,
                        watch_type = EXCLUDED.watch_type,
                        sanitized_query_or_url = EXCLUDED.sanitized_query_or_url,
                        match_criteria = EXCLUDED.match_criteria,
                        cadence_hours = EXCLUDED.cadence_hours,
                        last_checked_at = EXCLUDED.last_checked_at,
                        next_check_at = EXCLUDED.next_check_at,
                        last_content_hash = EXCLUDED.last_content_hash,
                        quiet_cooldown_until = EXCLUDED.quiet_cooldown_until,
                        status = EXCLUDED.status,
                        updated_at = NOW();
                    """,
                    (
                        str(open_loop.id),
                        str(open_loop.intent_id) if open_loop.intent_id else None,
                        open_loop.watch_type,
                        open_loop.sanitized_query_or_url,
                        open_loop.match_criteria,
                        open_loop.cadence_hours,
                        open_loop.last_checked_at,
                        open_loop.next_check_at,
                        open_loop.last_content_hash,
                        open_loop.quiet_cooldown_until,
                        open_loop.status,
                    ),
                )
        return open_loop

    def list_open_loops(self, *, status: str | None = None) -> list[OpenLoop]:
        """Lists OpenLoops optionally filtered by status."""
        query = [
            """
            SELECT id, intent_id, watch_type, sanitized_query_or_url, match_criteria,
                   cadence_hours, last_checked_at, next_check_at, last_content_hash,
                   quiet_cooldown_until, status
            FROM open_loops
            """
        ]
        params: list[Any] = []
        if status is not None:
            query.append("WHERE status = %s")
            params.append(status)

        query.append("ORDER BY next_check_at ASC;")
        sql = " ".join(query)

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params) if params else ())
                rows = cur.fetchall()
                return [self._row_to_open_loop(row) for row in rows]

    def insert_open_loop(self, open_loop: OpenLoop) -> OpenLoop:
        """Alias for upsert_open_loop."""
        return self.upsert_open_loop(open_loop)

    def get_open_loop(self, open_loop_id: UUID | str) -> OpenLoop | None:
        """Retrieves a single OpenLoop by ID."""
        sql = """
        SELECT id, intent_id, watch_type, sanitized_query_or_url, match_criteria,
               cadence_hours, last_checked_at, next_check_at, last_content_hash,
               quiet_cooldown_until, status
        FROM open_loops
        WHERE id = %s;
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (str(open_loop_id),))
                row = cur.fetchone()
                return self._row_to_open_loop(row) if row else None

    def list_due_open_loops(self, now: datetime | None = None) -> list[OpenLoop]:
        """Lists active open loops whose next_check_at <= now."""
        cutoff = now or datetime.now(timezone.utc)
        sql = """
        SELECT id, intent_id, watch_type, sanitized_query_or_url, match_criteria,
               cadence_hours, last_checked_at, next_check_at, last_content_hash,
               quiet_cooldown_until, status
        FROM open_loops
        WHERE status = 'active' AND next_check_at <= %s
        ORDER BY next_check_at ASC;
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (cutoff,))
                rows = cur.fetchall()
                return [self._row_to_open_loop(row) for row in rows]

    def update_open_loop_watch_state(
        self,
        open_loop_id: UUID | str,
        *,
        last_checked_at: datetime,
        next_check_at: datetime,
        last_content_hash: str | None = None,
        quiet_cooldown_until: datetime | None = None,
        status: str | None = None,
    ) -> None:
        """Updates check timestamps, content hash, and status of an OpenLoop."""
        set_clauses = [
            "last_checked_at = %s",
            "next_check_at = %s",
            "updated_at = NOW()",
        ]
        params: list[Any] = [last_checked_at, next_check_at]
        if last_content_hash is not None:
            set_clauses.append("last_content_hash = %s")
            params.append(last_content_hash)
        if quiet_cooldown_until is not None:
            set_clauses.append("quiet_cooldown_until = %s")
            params.append(quiet_cooldown_until)
        if status is not None:
            set_clauses.append("status = %s")
            params.append(status)
        params.append(str(open_loop_id))
        sql = f"""
        UPDATE open_loops
        SET {', '.join(set_clauses)}
        WHERE id = %s;
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))

    def cancel_or_snooze_loops_for_intent(
        self,
        intent_id: UUID | str,
        *,
        status: str | None = None,
        next_check_at: datetime | None = None,
        quiet_cooldown_until: datetime | None = None,
    ) -> int:
        """Cancels or snoozes all open loops linked to an intent hypothesis."""
        set_clauses: list[str] = ["updated_at = NOW()"]
        params: list[Any] = []

        if status is not None:
            set_clauses.append("status = %s")
            params.append(status)

        if next_check_at is not None:
            set_clauses.append("next_check_at = %s")
            params.append(next_check_at)

        if quiet_cooldown_until is not None:
            set_clauses.append("quiet_cooldown_until = %s")
            params.append(quiet_cooldown_until)

        params.append(str(intent_id))
        sql = f"""
        UPDATE open_loops
        SET {', '.join(set_clauses)}
        WHERE intent_id = %s;
        """

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                return cur.rowcount

    update_intent_hypothesis = upsert_intent_hypothesis

    # ========================================================================
    # Task 7 Domain CRUD: Notifications
    # ========================================================================

    def insert_notification(self, notification: NotificationOut) -> NotificationOut:
        """Inserts or updates a Notification record."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                evidence_json = (
                    Jsonb(notification.evidence_urls)
                    if Jsonb is not None
                    else json.dumps(notification.evidence_urls)
                )
                cur.execute(
                    """
                    INSERT INTO notifications (
                        id, open_loop_id, intent_id, title, summary,
                        evidence_urls, status, created_at, acted_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        open_loop_id = EXCLUDED.open_loop_id,
                        intent_id = EXCLUDED.intent_id,
                        title = EXCLUDED.title,
                        summary = EXCLUDED.summary,
                        evidence_urls = EXCLUDED.evidence_urls,
                        status = EXCLUDED.status,
                        acted_at = EXCLUDED.acted_at;
                    """,
                    (
                        str(notification.id),
                        str(notification.open_loop_id) if notification.open_loop_id else None,
                        str(notification.intent_id) if notification.intent_id else None,
                        notification.title,
                        notification.summary,
                        evidence_json,
                        notification.status,
                        notification.created_at,
                        notification.acted_at,
                    ),
                )
        return notification

    def get_notification(self, notification_id: UUID | str) -> NotificationOut | None:
        """Retrieves a single Notification by ID."""
        sql = """
        SELECT id, open_loop_id, intent_id, title, summary,
               evidence_urls, status, created_at, acted_at
        FROM notifications
        WHERE id = %s;
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (str(notification_id),))
                row = cur.fetchone()
                return self._row_to_notification(row) if row else None

    def list_recent_notifications(
        self,
        since: datetime | None = None,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[NotificationOut]:
        """Lists recent notifications ordered by created_at DESC."""
        query = [
            """
            SELECT id, open_loop_id, intent_id, title, summary,
                   evidence_urls, status, created_at, acted_at
            FROM notifications
            """
        ]
        clauses: list[str] = []
        params: list[Any] = []
        if since is not None:
            clauses.append("created_at >= %s")
            params.append(since)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)
        if clauses:
            query.append("WHERE " + " AND ".join(clauses))
        query.append("ORDER BY created_at DESC LIMIT %s;")
        params.append(limit)
        sql = " ".join(query)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                return [self._row_to_notification(row) for row in rows]

    def count_unprompted_notifications_since(self, since: datetime) -> int:
        """Counts unprompted watch notifications created since the given timestamp."""
        sql = """
        SELECT COUNT(*)
        FROM notifications
        WHERE created_at >= %s AND open_loop_id IS NOT NULL;
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (since,))
                row = cur.fetchone()
                return int(row[0]) if row and row[0] is not None else 0

    def mark_notification_read(
        self,
        notification_id: UUID | str,
        status: str = "confirmed",
    ) -> None:
        """Updates status and acted_at timestamp on a notification."""
        sql = """
        UPDATE notifications
        SET status = %s, acted_at = NOW()
        WHERE id = %s;
        """
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (status, str(notification_id)))

    # ========================================================================
    # Task 5 Domain CRUD: Learning Topics
    # ========================================================================

    def upsert_learning_topic(
        self,
        topic_slug: str,
        concept_name: str,
        mastery_delta: float = 0.0,
        demonstrated_signals: list[dict] = (),
        gaps: list[str] = (),
    ) -> dict[str, Any]:
        """Upserts a user learning topic, adjusting mastery estimate and merging signals and gaps."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT topic_slug, concept_name, mastery_estimate, demonstrated_signals, gaps,
                           last_practiced_at, created_at, updated_at
                    FROM learning_topics
                    WHERE topic_slug = %s;
                    """,
                    (topic_slug,),
                )
                existing = cur.fetchone()

                if existing is not None:
                    _, cur_name, cur_mastery, cur_signals, cur_gaps, _, _, _ = existing
                    if isinstance(cur_signals, str):
                        try:
                            cur_signals = json.loads(cur_signals)
                        except Exception:
                            cur_signals = []
                    elif hasattr(cur_signals, "obj"):
                        cur_signals = cur_signals.obj
                    if isinstance(cur_gaps, str):
                        try:
                            cur_gaps = json.loads(cur_gaps)
                        except Exception:
                            cur_gaps = []
                    elif hasattr(cur_gaps, "obj"):
                        cur_gaps = cur_gaps.obj

                    new_mastery = min(1.0, max(0.0, float(cur_mastery) + float(mastery_delta)))
                    new_signals = list(cur_signals or []) + list(demonstrated_signals or [])
                    merged_gaps = list(dict.fromkeys(list(cur_gaps or []) + list(gaps or [])))
                    sig_json = Jsonb(new_signals) if Jsonb is not None else json.dumps(new_signals)
                    gaps_json = Jsonb(merged_gaps) if Jsonb is not None else json.dumps(merged_gaps)

                    cur.execute(
                        """
                        UPDATE learning_topics
                        SET concept_name = %s,
                            mastery_estimate = %s,
                            demonstrated_signals = %s,
                            gaps = %s,
                            last_practiced_at = NOW(),
                            updated_at = NOW()
                        WHERE topic_slug = %s
                        RETURNING topic_slug, concept_name, mastery_estimate, demonstrated_signals, gaps,
                                  last_practiced_at, created_at, updated_at;
                        """,
                        (concept_name or cur_name, new_mastery, sig_json, gaps_json, topic_slug),
                    )
                    row = cur.fetchone()
                else:
                    new_mastery = min(1.0, max(0.0, float(mastery_delta)))
                    new_signals = list(demonstrated_signals or [])
                    merged_gaps = list(dict.fromkeys(list(gaps or [])))
                    sig_json = Jsonb(new_signals) if Jsonb is not None else json.dumps(new_signals)
                    gaps_json = Jsonb(merged_gaps) if Jsonb is not None else json.dumps(merged_gaps)

                    cur.execute(
                        """
                        INSERT INTO learning_topics (
                            topic_slug, concept_name, mastery_estimate, demonstrated_signals, gaps,
                            last_practiced_at, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, NOW(), NOW(), NOW())
                        RETURNING topic_slug, concept_name, mastery_estimate, demonstrated_signals, gaps,
                                  last_practiced_at, created_at, updated_at;
                        """,
                        (topic_slug, concept_name, new_mastery, sig_json, gaps_json),
                    )
                    row = cur.fetchone()

                return self._row_to_learning_topic(row)

    def list_learning_topics(self, limit: int = 50) -> list[dict[str, Any]]:
        """Lists learning topics ordered by last_practiced_at descending."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT topic_slug, concept_name, mastery_estimate, demonstrated_signals, gaps,
                           last_practiced_at, created_at, updated_at
                    FROM learning_topics
                    ORDER BY last_practiced_at DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
                return [self._row_to_learning_topic(row) for row in rows]

    def insert_audit_log(
        self,
        action: str,
        actor: str = "system",
        action_proposal_id: UUID | str | None = None,
        details: dict[str, Any] | None = None,
    ) -> UUID:
        """Inserts an immutable audit trace entry."""
        log_id = uuid4()
        details_val = (
            Jsonb(details or {})
            if Jsonb is not None
            else json.dumps(details or {})
        )
        prop_id = UUID(str(action_proposal_id)) if action_proposal_id else None

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_logs (id, action_proposal_id, actor, action, details, created_at)
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    RETURNING id;
                    """,
                    (log_id, prop_id, actor, action, details_val),
                )
                row = cur.fetchone()
                return UUID(str(row[0])) if row else log_id

    def list_audit_logs(
        self,
        limit: int = 50,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lists audit log entries in reverse chronological order."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                if action:
                    cur.execute(
                        """
                        SELECT id, action_proposal_id, actor, action, details, created_at
                        FROM audit_logs
                        WHERE action = %s
                        ORDER BY created_at DESC
                        LIMIT %s;
                        """,
                        (action, limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, action_proposal_id, actor, action, details, created_at
                        FROM audit_logs
                        ORDER BY created_at DESC
                        LIMIT %s;
                        """,
                        (limit,),
                    )
                rows = cur.fetchall()
                return [self._row_to_audit_log(row) for row in rows]

    def insert_action_proposal(self, proposal: ActionProposal) -> ActionProposal:
        """Inserts or updates an action proposal."""
        payload_val = (
            Jsonb(proposal.payload)
            if Jsonb is not None
            else json.dumps(proposal.payload)
        )
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO action_proposals (
                        id, action_type, source_trusted, target_scope, classification,
                        policy_rule_reason, client_target, status, payload, created_at, resolved_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        status = EXCLUDED.status,
                        resolved_at = EXCLUDED.resolved_at
                    RETURNING id, action_type, source_trusted, target_scope, classification,
                              policy_rule_reason, client_target, status, payload, created_at, resolved_at;
                    """,
                    (
                        proposal.id,
                        proposal.action_type,
                        proposal.source_trusted,
                        proposal.target_scope,
                        proposal.classification,
                        proposal.policy_rule_reason,
                        proposal.client_target,
                        proposal.status,
                        payload_val,
                        proposal.created_at,
                        proposal.resolved_at,
                    ),
                )
                row = cur.fetchone()
                return self._row_to_action_proposal(row)

    def list_pending_action_proposals(self, limit: int = 50) -> list[ActionProposal]:
        """Lists pending action proposals awaiting resolution."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, action_type, source_trusted, target_scope, classification,
                           policy_rule_reason, client_target, status, payload, created_at, resolved_at
                    FROM action_proposals
                    WHERE status = 'pending_approval'
                    ORDER BY created_at ASC
                    LIMIT %s;
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
                return [self._row_to_action_proposal(row) for row in rows]

    def get_action_proposal(self, proposal_id: UUID | str) -> ActionProposal | None:
        """Retrieves an action proposal by ID."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, action_type, source_trusted, target_scope, classification,
                           policy_rule_reason, client_target, status, payload, created_at, resolved_at
                    FROM action_proposals
                    WHERE id = %s;
                    """,
                    (UUID(str(proposal_id)),),
                )
                row = cur.fetchone()
                return self._row_to_action_proposal(row) if row else None

    def resolve_action_proposal(
        self,
        proposal_id: UUID | str,
        status: ActionProposalStatus,
        resolved_at: datetime | None = None,
    ) -> ActionProposal | None:
        """Updates the status and resolution timestamp of an action proposal."""
        res_at = resolved_at or datetime.now(timezone.utc)
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE action_proposals
                    SET status = %s, resolved_at = %s
                    WHERE id = %s
                    RETURNING id, action_type, source_trusted, target_scope, classification,
                              policy_rule_reason, client_target, status, payload, created_at, resolved_at;
                    """,
                    (status, res_at, UUID(str(proposal_id))),
                )
                row = cur.fetchone()
                return self._row_to_action_proposal(row) if row else None

    def count_memories(self, status: str | None = None) -> int:
        """Counts stored memories, optionally filtering by status."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                if status:
                    cur.execute(
                        "SELECT COUNT(*) FROM memories WHERE status = %s;",
                        (status,),
                    )
                else:
                    cur.execute("SELECT COUNT(*) FROM memories;")
                row = cur.fetchone()
                return int(row[0]) if row else 0

    def count_events(self) -> int:
        """Counts total ingested events."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM events;")
                row = cur.fetchone()
                return int(row[0]) if row else 0

    def get_source_permissions(self, source: str) -> dict[str, Any] | None:
        """Fetches permissions for a specific source."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT source, allowed, paused, default_privacy_tier, retention_days, updated_at
                    FROM source_permissions
                    WHERE source = %s;
                    """,
                    (source,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return {
                    "source": row[0],
                    "allowed": row[1],
                    "paused": row[2],
                    "default_privacy_tier": row[3],
                    "retention_days": row[4],
                    "updated_at": row[5],
                }

    def list_source_permissions(self) -> list[dict[str, Any]]:
        """Lists permissions across all registered sources."""
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT source, allowed, paused, default_privacy_tier, retention_days, updated_at
                    FROM source_permissions
                    ORDER BY source ASC;
                    """
                )
                rows = cur.fetchall()
                return [
                    {
                        "source": r[0],
                        "allowed": r[1],
                        "paused": r[2],
                        "default_privacy_tier": r[3],
                        "retention_days": r[4],
                        "updated_at": r[5],
                    }
                    for r in rows
                ]

    def cascading_forget_scope(
        self,
        scope_type: str,
        scope_value: str,
    ) -> tuple[list[str], dict[str, int]]:
        """Cascades deletion across events, memories, claims, loops, intents, notifications, and topics.
        Returns (deleted_event_ids, deleted_counts).
        """
        if scope_type not in ("memory_id", "domain", "date_range"):
            raise ValueError(
                f"Invalid scope_type: '{scope_type}'. Must be 'memory_id', 'domain', or 'date_range'."
            )

        start_dt: datetime | None = None
        end_dt: datetime | None = None
        if scope_type == "date_range":
            val = scope_value.strip()
            parts: list[str] = []
            if ".." in val:
                parts = [p.strip() for p in val.split("..", 1)]
            elif "," in val:
                parts = [p.strip() for p in val.split(",", 1)]
            elif "/" in val:
                parts = [p.strip() for p in val.split("/", 1)]
            else:
                raise ValueError(
                    f"Invalid date_range format: '{scope_value}'. Expected 'start..end', 'start,end', or 'start/end'."
                )

            try:
                start_raw = parts[0]
                end_raw = parts[1]
                start_dt = datetime.fromisoformat(start_raw)
                end_dt = datetime.fromisoformat(end_raw)
            except Exception as e:
                raise ValueError(f"Invalid date_range timestamps in '{scope_value}': {e}") from e

            # If date only (10 chars), expand to full day boundary
            if len(start_raw) == 10:
                start_dt = start_dt.replace(hour=0, minute=0, second=0, microsecond=0)
            if len(end_raw) == 10:
                end_dt = end_dt.replace(hour=23, minute=59, second=59, microsecond=999999)

            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=timezone.utc)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=timezone.utc)

            if start_dt > end_dt:
                raise ValueError(f"Invalid date_range: start {start_dt} cannot be after end {end_dt}.")

        with self.get_connection() as conn:
            with conn.cursor() as cur:
                # 1. Identify matching event IDs
                deleted_event_ids: list[str] = []
                if scope_type == "domain":
                    cur.execute(
                        """
                        SELECT id FROM events
                        WHERE domain_or_app ILIKE %s
                           OR content_text ILIKE %s
                           OR title ILIKE %s
                           OR raw_payload::text ILIKE %s;
                        """,
                        (f"%{scope_value}%", f"%{scope_value}%", f"%{scope_value}%", f"%{scope_value}%"),
                    )
                    deleted_event_ids = [str(r[0]) for r in cur.fetchall()]
                elif scope_type == "date_range":
                    cur.execute(
                        """
                        SELECT id FROM events
                        WHERE timestamp >= %s AND timestamp <= %s;
                        """,
                        (start_dt, end_dt),
                    )
                    deleted_event_ids = [str(r[0]) for r in cur.fetchall()]
                elif scope_type == "memory_id":
                    cur.execute(
                        """
                        SELECT event_id FROM memory_evidence
                        WHERE memory_id = %s;
                        """,
                        (UUID(scope_value),),
                    )
                    deleted_event_ids = [str(r[0]) for r in cur.fetchall()]

                # 2. Identify target memories to delete
                target_memory_ids: list[str] = []
                if scope_type == "memory_id":
                    target_memory_ids = [scope_value]
                elif scope_type == "domain":
                    cur.execute(
                        """
                        SELECT DISTINCT m.id
                        FROM memories m
                        LEFT JOIN memory_evidence me ON m.id = me.memory_id
                        WHERE (me.event_id::text = ANY(%s))
                           OR m.summary ILIKE %s
                           OR m.detail ILIKE %s;
                        """,
                        (deleted_event_ids, f"%{scope_value}%", f"%{scope_value}%"),
                    )
                    target_memory_ids = [str(r[0]) for r in cur.fetchall()]
                elif scope_type == "date_range":
                    cur.execute(
                        """
                        SELECT DISTINCT m.id
                        FROM memories m
                        LEFT JOIN memory_evidence me ON m.id = me.memory_id
                        WHERE (me.event_id::text = ANY(%s))
                           OR (m.first_seen_at >= %s AND m.first_seen_at <= %s);
                        """,
                        (deleted_event_ids, start_dt, end_dt),
                    )
                    target_memory_ids = [str(r[0]) for r in cur.fetchall()]

                # 3. Identify target world claims
                target_claim_ids: list[str] = []
                if scope_type == "domain":
                    cur.execute(
                        """
                        SELECT DISTINCT wc.id
                        FROM world_claims wc
                        LEFT JOIN claim_evidence ce ON wc.id = ce.claim_id
                        WHERE wc.source_url ILIKE %s
                           OR wc.claim_text ILIKE %s
                           OR (ce.event_id::text = ANY(%s));
                        """,
                        (f"%{scope_value}%", f"%{scope_value}%", deleted_event_ids),
                    )
                    target_claim_ids = [str(r[0]) for r in cur.fetchall()]
                elif scope_type == "date_range":
                    cur.execute(
                        """
                        SELECT DISTINCT wc.id
                        FROM world_claims wc
                        LEFT JOIN claim_evidence ce ON wc.id = ce.claim_id
                        WHERE (wc.observed_timestamp >= %s AND wc.observed_timestamp <= %s)
                           OR (ce.event_id::text = ANY(%s));
                        """,
                        (start_dt, end_dt, deleted_event_ids),
                    )
                    target_claim_ids = [str(r[0]) for r in cur.fetchall()]
                elif scope_type == "memory_id" and deleted_event_ids:
                    cur.execute(
                        """
                        SELECT DISTINCT claim_id FROM claim_evidence
                        WHERE event_id::text = ANY(%s);
                        """,
                        (deleted_event_ids,),
                    )
                    target_claim_ids = [str(r[0]) for r in cur.fetchall()]

                # 4. Identify target intent hypotheses
                target_intent_ids: list[str] = []
                if scope_type == "domain":
                    cur.execute(
                        """
                        SELECT id FROM intent_hypotheses
                        WHERE title ILIKE %s
                           OR latent_goal ILIKE %s
                           OR user_feedback_note ILIKE %s
                           OR supporting_evidence::text ILIKE %s
                           OR contradictory_evidence::text ILIKE %s;
                        """,
                        (
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                        ),
                    )
                    target_intent_ids = [str(r[0]) for r in cur.fetchall()]

                # 5. Identify target open loops
                target_loop_ids: list[str] = []
                if scope_type == "domain":
                    cur.execute(
                        """
                        SELECT id FROM open_loops
                        WHERE sanitized_query_or_url ILIKE %s
                           OR match_criteria ILIKE %s
                           OR (intent_id::text = ANY(%s));
                        """,
                        (f"%{scope_value}%", f"%{scope_value}%", target_intent_ids),
                    )
                    target_loop_ids = [str(r[0]) for r in cur.fetchall()]
                else:
                    if target_intent_ids:
                        cur.execute(
                            """
                            SELECT id FROM open_loops
                            WHERE intent_id::text = ANY(%s);
                            """,
                            (target_intent_ids,),
                        )
                        target_loop_ids = [str(r[0]) for r in cur.fetchall()]

                # 6. Identify target notifications
                target_notif_ids: list[str] = []
                if scope_type == "domain":
                    cur.execute(
                        """
                        SELECT id FROM notifications
                        WHERE title ILIKE %s
                           OR summary ILIKE %s
                           OR evidence_urls::text ILIKE %s
                           OR (open_loop_id::text = ANY(%s))
                           OR (intent_id::text = ANY(%s));
                        """,
                        (
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            target_loop_ids,
                            target_intent_ids,
                        ),
                    )
                    target_notif_ids = [str(r[0]) for r in cur.fetchall()]
                else:
                    if target_loop_ids or target_intent_ids:
                        cur.execute(
                            """
                            SELECT id FROM notifications
                            WHERE (open_loop_id::text = ANY(%s))
                               OR (intent_id::text = ANY(%s));
                            """,
                            (target_loop_ids, target_intent_ids),
                        )
                        target_notif_ids = [str(r[0]) for r in cur.fetchall()]

                # 7. Identify target learning topics
                target_topic_slugs: list[str] = []
                if scope_type == "domain":
                    cur.execute(
                        """
                        SELECT topic_slug FROM learning_topics
                        WHERE topic_slug ILIKE %s
                           OR concept_name ILIKE %s
                           OR demonstrated_signals::text ILIKE %s
                           OR gaps::text ILIKE %s;
                        """,
                        (
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                            f"%{scope_value}%",
                        ),
                    )
                    target_topic_slugs = [str(r[0]) for r in cur.fetchall()]

                # --- Execute Deletions ---
                del_counts: dict[str, int] = {
                    "events": 0,
                    "memories": 0,
                    "memory_evidence": 0,
                    "world_claims": 0,
                    "claim_evidence": 0,
                    "intent_hypotheses": 0,
                    "open_loops": 0,
                    "notifications": 0,
                    "learning_topics": 0,
                }

                # Delete notifications
                if target_notif_ids:
                    cur.execute(
                        "DELETE FROM notifications WHERE id::text = ANY(%s);",
                        (target_notif_ids,),
                    )
                    del_counts["notifications"] = cur.rowcount

                # Delete open loops
                if target_loop_ids:
                    cur.execute(
                        "DELETE FROM open_loops WHERE id::text = ANY(%s);",
                        (target_loop_ids,),
                    )
                    del_counts["open_loops"] = cur.rowcount

                # Delete intent hypotheses
                if target_intent_ids:
                    cur.execute(
                        "DELETE FROM intent_hypotheses WHERE id::text = ANY(%s);",
                        (target_intent_ids,),
                    )
                    del_counts["intent_hypotheses"] = cur.rowcount

                # Delete claim evidence and world claims
                if target_claim_ids or deleted_event_ids:
                    cur.execute(
                        """
                        DELETE FROM claim_evidence
                        WHERE (claim_id::text = ANY(%s))
                           OR (event_id::text = ANY(%s));
                        """,
                        (target_claim_ids, deleted_event_ids),
                    )
                    del_counts["claim_evidence"] = cur.rowcount
                if target_claim_ids:
                    cur.execute(
                        "DELETE FROM world_claims WHERE id::text = ANY(%s);",
                        (target_claim_ids,),
                    )
                    del_counts["world_claims"] = cur.rowcount

                # Delete memory evidence and memories
                if target_memory_ids or deleted_event_ids:
                    cur.execute(
                        """
                        DELETE FROM memory_evidence
                        WHERE (memory_id::text = ANY(%s))
                           OR (event_id::text = ANY(%s));
                        """,
                        (target_memory_ids, deleted_event_ids),
                    )
                    del_counts["memory_evidence"] = cur.rowcount
                if target_memory_ids:
                    cur.execute(
                        "DELETE FROM memories WHERE id::text = ANY(%s);",
                        (target_memory_ids,),
                    )
                    del_counts["memories"] = cur.rowcount

                # Delete learning topics
                if target_topic_slugs:
                    cur.execute(
                        "DELETE FROM learning_topics WHERE topic_slug = ANY(%s);",
                        (target_topic_slugs,),
                    )
                    del_counts["learning_topics"] = cur.rowcount

                # Delete events
                if deleted_event_ids:
                    cur.execute(
                        "DELETE FROM events WHERE id::text = ANY(%s);",
                        (deleted_event_ids,),
                    )
                    del_counts["events"] = cur.rowcount

                return (deleted_event_ids, del_counts)

    # ========================================================================
    # Row conversion helpers
    # ========================================================================

    def _row_to_event_record(self, row: tuple[Any, ...]) -> EventRecord:
        """Converts raw database tuple into validated EventRecord model."""
        (
            r_id,
            r_source,
            r_event_type,
            r_timestamp,
            r_ingested_at,
            r_dedupe_hash,
            r_privacy_tier,
            r_domain_or_app,
            r_title,
            r_raw_payload,
            r_content_text,
            r_consolidated_at,
        ) = row

        if isinstance(r_id, str):
            r_id = UUID(r_id)
        if isinstance(r_raw_payload, str):
            try:
                r_raw_payload = json.loads(r_raw_payload)
            except Exception:
                r_raw_payload = {}
        elif hasattr(r_raw_payload, "obj"):
            r_raw_payload = r_raw_payload.obj

        return EventRecord(
            id=r_id,
            source=r_source,
            event_type=r_event_type,
            timestamp=r_timestamp,
            ingested_at=r_ingested_at,
            dedupe_hash=r_dedupe_hash,
            privacy_tier=r_privacy_tier,
            domain_or_app=r_domain_or_app,
            title=r_title,
            raw_payload=r_raw_payload or {},
            content_text=r_content_text,
            consolidated_at=r_consolidated_at,
        )

    def _row_to_memory_record(self, row: tuple[Any, ...]) -> MemoryRecord:
        """Converts raw database tuple into validated MemoryRecord model."""
        (
            r_id,
            r_plane,
            r_privacy_tier,
            r_summary,
            r_detail,
            r_status,
            r_confidence,
            r_embedding,
            r_embedding_model,
            r_first_seen_at,
            r_last_seen_at,
            r_superseded_by,
        ) = row

        if isinstance(r_id, str):
            r_id = UUID(r_id)
        if isinstance(r_superseded_by, str):
            r_superseded_by = UUID(r_superseded_by)

        vec: list[float] | None = None
        if isinstance(r_embedding, str):
            cleaned = r_embedding.strip("[]")
            if cleaned:
                try:
                    vec = [float(x.strip()) for x in cleaned.split(",")]
                except ValueError:
                    vec = None
        elif isinstance(r_embedding, list):
            vec = [float(x) for x in r_embedding]

        return MemoryRecord(
            id=r_id,
            plane=r_plane,
            privacy_tier=r_privacy_tier,
            summary=r_summary,
            detail=r_detail or "",
            status=r_status,
            confidence=float(r_confidence),
            embedding=vec,
            embedding_model=r_embedding_model,
            first_seen_at=r_first_seen_at,
            last_seen_at=r_last_seen_at,
            superseded_by=r_superseded_by,
        )

    def _row_to_intent_hypothesis(self, row: tuple[Any, ...]) -> IntentHypothesis:
        """Converts raw database tuple into validated IntentHypothesis model."""
        (
            r_id,
            r_title,
            r_latent_goal,
            r_privacy_tier,
            r_status,
            r_confidence,
            r_supporting,
            r_contradictory,
            r_entities,
            r_first_obs,
            r_last_obs,
            r_reassess,
            r_feedback,
        ) = row

        if isinstance(r_id, str):
            r_id = UUID(r_id)
        if isinstance(r_supporting, str):
            try:
                r_supporting = json.loads(r_supporting)
            except Exception:
                r_supporting = []
        elif hasattr(r_supporting, "obj"):
            r_supporting = r_supporting.obj

        if isinstance(r_contradictory, str):
            try:
                r_contradictory = json.loads(r_contradictory)
            except Exception:
                r_contradictory = []
        elif hasattr(r_contradictory, "obj"):
            r_contradictory = r_contradictory.obj

        return IntentHypothesis(
            id=r_id,
            title=r_title,
            latent_goal=r_latent_goal,
            privacy_tier=r_privacy_tier,
            status=r_status,
            confidence=float(r_confidence),
            supporting_evidence=r_supporting or [],
            contradictory_evidence=r_contradictory or [],
            related_entities=list(r_entities or []),
            first_observed_at=r_first_obs,
            last_observed_at=r_last_obs,
            reassessment_date=r_reassess,
            user_feedback_note=r_feedback or "",
        )

    def _row_to_open_loop(self, row: tuple[Any, ...]) -> OpenLoop:
        """Converts raw database tuple into validated OpenLoop model."""
        (
            r_id,
            r_intent_id,
            r_watch_type,
            r_query_or_url,
            r_criteria,
            r_cadence,
            r_last_checked,
            r_next_check,
            r_last_hash,
            r_cooldown,
            r_status,
        ) = row

        if isinstance(r_id, str):
            r_id = UUID(r_id)
        if isinstance(r_intent_id, str):
            r_intent_id = UUID(r_intent_id)

        return OpenLoop(
            id=r_id,
            intent_id=r_intent_id,
            watch_type=r_watch_type,
            sanitized_query_or_url=r_query_or_url,
            match_criteria=r_criteria or "",
            cadence_hours=int(r_cadence),
            last_checked_at=r_last_checked,
            next_check_at=r_next_check,
            last_content_hash=r_last_hash or "",
            quiet_cooldown_until=r_cooldown,
            status=r_status,
        )

    def _row_to_learning_topic(self, row: tuple[Any, ...]) -> dict[str, Any]:
        """Converts raw database tuple into learning topic dictionary."""
        slug, name, mastery, signals, gaps, practiced_at, created_at, updated_at = row
        if isinstance(signals, str):
            try:
                signals = json.loads(signals)
            except Exception:
                signals = []
        elif hasattr(signals, "obj"):
            signals = signals.obj

        if isinstance(gaps, str):
            try:
                gaps = json.loads(gaps)
            except Exception:
                gaps = []
        elif hasattr(gaps, "obj"):
            gaps = gaps.obj

        return {
            "topic_slug": slug,
            "concept_name": name,
            "mastery_estimate": float(mastery),
            "demonstrated_signals": signals or [],
            "gaps": gaps or [],
            "last_practiced_at": practiced_at,
            "created_at": created_at,
            "updated_at": updated_at,
        }

    def _row_to_world_claim(self, row: tuple[Any, ...]) -> WorldClaim:
        """Converts raw database tuple into validated WorldClaim model."""
        (
            r_id,
            r_claim_text,
            r_verification_status,
            r_confidence,
            r_source_url,
            r_source_pub_date,
            r_observed_ts,
            r_embedding,
            r_embedding_model,
        ) = row[:9]

        if isinstance(r_id, str):
            r_id = UUID(r_id)

        vec: list[float] | None = None
        if isinstance(r_embedding, str):
            cleaned = r_embedding.strip("[]")
            if cleaned:
                try:
                    vec = [float(x.strip()) for x in cleaned.split(",")]
                except ValueError:
                    vec = None
        elif isinstance(r_embedding, list):
            vec = [float(x) for x in r_embedding]

        return WorldClaim(
            id=r_id,
            claim_text=r_claim_text,
            verification_status=r_verification_status,
            confidence=float(r_confidence),
            source_url=r_source_url or "",
            source_publication_date=r_source_pub_date,
            observed_timestamp=r_observed_ts,
            embedding=vec,
            embedding_model=r_embedding_model or "nomic-embed-text",
        )

    def _row_to_notification(self, row: tuple[Any, ...]) -> NotificationOut:
        """Converts raw DB row into NotificationOut domain model."""
        (
            notif_id,
            open_loop_id,
            intent_id,
            title,
            summary,
            evidence_urls_raw,
            status,
            created_at,
            acted_at,
        ) = row

        if isinstance(evidence_urls_raw, str):
            try:
                evidence_urls = json.loads(evidence_urls_raw)
            except Exception:
                evidence_urls = []
        elif isinstance(evidence_urls_raw, list):
            evidence_urls = evidence_urls_raw
        else:
            evidence_urls = []

        return NotificationOut(
            id=UUID(str(notif_id)),
            open_loop_id=UUID(str(open_loop_id)) if open_loop_id else None,
            intent_id=UUID(str(intent_id)) if intent_id else None,
            title=str(title),
            summary=str(summary),
            evidence_urls=evidence_urls,
            status=status,
            created_at=created_at,
            acted_at=acted_at,
        )

    def _row_to_action_proposal(self, row: tuple[Any, ...]) -> ActionProposal:
        """Converts raw database tuple into validated ActionProposal model."""
        (
            r_id,
            r_action_type,
            r_source_trusted,
            r_target_scope,
            r_classification,
            r_policy_rule_reason,
            r_client_target,
            r_status,
            r_payload,
            r_created_at,
            r_resolved_at,
        ) = row

        payload: dict[str, Any] = {}
        if isinstance(r_payload, dict):
            payload = r_payload
        elif isinstance(r_payload, str):
            try:
                payload = json.loads(r_payload)
            except Exception:
                payload = {}

        return ActionProposal(
            id=UUID(str(r_id)),
            action_type=str(r_action_type),
            source_trusted=bool(r_source_trusted),
            target_scope=str(r_target_scope),
            classification=r_classification,
            policy_rule_reason=str(r_policy_rule_reason),
            client_target=r_client_target,
            status=r_status,
            payload=payload,
            created_at=r_created_at,
            resolved_at=r_resolved_at,
        )

    def _row_to_audit_log(self, row: tuple[Any, ...]) -> dict[str, Any]:
        """Converts raw database tuple into audit log dictionary."""
        (
            r_id,
            r_action_proposal_id,
            r_actor,
            r_action,
            r_details,
            r_created_at,
        ) = row

        details: dict[str, Any] = {}
        if isinstance(r_details, dict):
            details = r_details
        elif isinstance(r_details, str):
            try:
                details = json.loads(r_details)
            except Exception:
                details = {}

        return {
            "id": UUID(str(r_id)),
            "action_proposal_id": UUID(str(r_action_proposal_id)) if r_action_proposal_id else None,
            "actor": str(r_actor),
            "action": str(r_action),
            "details": details,
            "created_at": r_created_at,
        }


def _calc_cosine_similarity(v1: list[float] | None, v2: list[float] | None) -> float:
    """Calculates cosine similarity between two float vectors."""
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0
    return dot / (norm1 * norm2)


def _calc_token_overlap_rank(query_tokens: list[str], text: str) -> float:
    """Calculates token overlap rank of query tokens against text."""
    if not query_tokens or not text:
        return 0.0
    text_lower = text.lower()
    text_words = set(re.findall(r"\b\w+\b", text_lower))
    matches = sum(1 for tok in query_tokens if tok in text_words or tok in text_lower)
    if matches == 0:
        return 0.0
    return float(matches) / max(len(query_tokens), 1)


def _dt_le(a: datetime | None, b: datetime | None) -> bool:
    """Safe comparison ensuring naive and aware datetimes are compared in UTC."""
    if a is None or b is None:
        return True
    a_norm = a if a.tzinfo is not None else a.replace(tzinfo=timezone.utc)
    b_norm = b if b.tzinfo is not None else b.replace(tzinfo=timezone.utc)
    return a_norm <= b_norm


def _dt_ge(a: datetime | None, b: datetime | None) -> bool:
    """Safe comparison ensuring naive and aware datetimes are compared in UTC (>=)."""
    if a is None or b is None:
        return True
    a_norm = a if a.tzinfo is not None else a.replace(tzinfo=timezone.utc)
    b_norm = b if b.tzinfo is not None else b.replace(tzinfo=timezone.utc)
    return a_norm >= b_norm


# ============================================================================
# In-Memory Database Double for Hermetic Unit Testing
# ============================================================================


class _InMemoryDatabaseState:
    """Thread-safe in-memory state representing Postgres tables."""

    def __init__(self) -> None:
        self.sources: dict[str, dict[str, Any]] = {}
        self.source_permissions: dict[str, dict[str, Any]] = {}
        self.events: dict[str, dict[str, Any]] = {}
        self.events_by_hash: dict[str, str] = {}
        self.memories: dict[str, dict[str, Any]] = {}
        self.memory_evidence: list[dict[str, Any]] = []
        self.intent_hypotheses: dict[str, dict[str, Any]] = {}
        self.open_loops: dict[str, dict[str, Any]] = {}
        self.learning_topics: dict[str, dict[str, Any]] = {}
        self.world_claims: dict[str, dict[str, Any]] = {}
        self.claim_evidence: list[dict[str, Any]] = []
        self.notifications: dict[str, dict[str, Any]] = {}
        self.action_proposals: dict[str, dict[str, Any]] = {}
        self.audit_logs: list[dict[str, Any]] = []
        self.schema_ensured: bool = False


class _InMemoryCursor:
    """Cursor double emulating psycopg cursor behavior over in-memory state."""

    def __init__(self, state: _InMemoryDatabaseState) -> None:
        self.state = state
        self.results: list[tuple[Any, ...]] = []
        self.rowcount: int = 0

    def __enter__(self) -> "_InMemoryCursor":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        pass

    def close(self) -> None:
        pass

    def fetchone(self) -> tuple[Any, ...] | None:
        if not self.results:
            return None
        return self.results.pop(0)

    def fetchall(self) -> list[tuple[Any, ...]]:
        res = list(self.results)
        self.results.clear()
        return res

    def execute(self, query: str, params: Any = None) -> None:
        q = query.strip()
        params = params or ()

        # 1. ensure_schema / DDL
        if "CREATE TABLE" in q or "CREATE EXTENSION" in q or q.startswith("--"):
            self.state.schema_ensured = True
            self.results = []
            self.rowcount = 0
            return

        # 2. INSERT INTO sources
        if "INSERT INTO sources" in q:
            source, desc = params[0], params[1]
            if source not in self.state.sources:
                self.state.sources[source] = {
                    "source": source,
                    "description": desc,
                    "created_at": datetime.now(timezone.utc),
                }
            self.results = []
            self.rowcount = 1
            return

        # 3. INSERT INTO source_permissions
        if "INSERT INTO source_permissions" in q:
            source, allowed, paused, default_tier, retention_days = (
                params[0],
                params[1],
                params[2],
                params[3],
                params[4],
            )
            self.state.source_permissions[source] = {
                "source": source,
                "allowed": allowed,
                "paused": paused,
                "default_privacy_tier": default_tier,
                "retention_days": retention_days,
                "updated_at": datetime.now(timezone.utc),
            }
            self.results = []
            self.rowcount = 1
            return

        # 4. SELECT FROM source_permissions
        if "FROM source_permissions" in q:
            source = params[0]
            if source in self.state.source_permissions:
                p = self.state.source_permissions[source]
                self.results = [
                    (
                        p["allowed"],
                        p["paused"],
                        p["default_privacy_tier"],
                        p["retention_days"],
                    )
                ]
            else:
                self.results = []
            self.rowcount = len(self.results)
            return

        # 5. INSERT INTO events ... RETURNING
        if "INSERT INTO events" in q:
            (
                e_id,
                e_source,
                e_type,
                e_ts,
                e_ingested_at,
                e_hash,
                e_tier,
                e_domain,
                e_title,
                e_payload,
                e_content,
            ) = params

            if e_hash in self.state.events_by_hash:
                self.results = []
                self.rowcount = 0
                return

            if isinstance(e_payload, str):
                try:
                    payload_obj = json.loads(e_payload)
                except Exception:
                    payload_obj = {}
            elif hasattr(e_payload, "obj"):
                payload_obj = e_payload.obj
            else:
                payload_obj = e_payload

            e_id_obj = UUID(str(e_id))
            e_id_str = str(e_id_obj)
            row_dict = {
                "id": e_id_obj,
                "source": e_source,
                "event_type": e_type,
                "timestamp": e_ts,
                "ingested_at": e_ingested_at,
                "dedupe_hash": e_hash,
                "privacy_tier": e_tier,
                "domain_or_app": e_domain,
                "title": e_title,
                "raw_payload": payload_obj,
                "content_text": e_content,
                "consolidated_at": None,
            }
            self.state.events[e_id_str] = row_dict
            self.state.events_by_hash[e_hash] = e_id_str
            self.results = [(e_id_obj, e_ingested_at)]
            self.rowcount = 1
            return

        # 6. SELECT FROM events WHERE dedupe_hash = %s
        if "FROM events" in q and "WHERE dedupe_hash = %s" in q:
            e_hash = params[0]
            if e_hash in self.state.events_by_hash:
                eid_str = self.state.events_by_hash[e_hash]
                r = self.state.events[eid_str]
                self.results = [
                    (
                        r["id"],
                        r["source"],
                        r["event_type"],
                        r["timestamp"],
                        r["ingested_at"],
                        r["dedupe_hash"],
                        r["privacy_tier"],
                        r["domain_or_app"],
                        r["title"],
                        r["raw_payload"],
                        r["content_text"],
                        r["consolidated_at"],
                    )
                ]
            else:
                self.results = []
            self.rowcount = len(self.results)
            return

        # 7. SELECT FROM events WHERE consolidated_at IS NULL AND privacy_tier = %s
        if "FROM events" in q and "consolidated_at IS NULL" in q:
            tier, limit = params[0], params[1]
            matching = [
                r
                for r in self.state.events.values()
                if r["consolidated_at"] is None and r["privacy_tier"] == tier
            ]
            matching.sort(key=lambda x: (x["timestamp"], x["ingested_at"]))
            sliced = matching[:limit]
            self.results = [
                (
                    r["id"],
                    r["source"],
                    r["event_type"],
                    r["timestamp"],
                    r["ingested_at"],
                    r["dedupe_hash"],
                    r["privacy_tier"],
                    r["domain_or_app"],
                    r["title"],
                    r["raw_payload"],
                    r["content_text"],
                    r["consolidated_at"],
                )
                for r in sliced
            ]
            self.rowcount = len(self.results)
            return

        # 7b. SELECT FROM events WHERE privacy_tier = ANY(%s) ... ORDER BY timestamp DESC
        if "FROM events" in q and "ORDER BY timestamp DESC" in q and "privacy_tier = ANY(%s)" in q:
            idx = 0
            allowed = set(params[idx])
            idx += 1
            source_filter: set[str] | None = None
            if "source = ANY(%s)" in q:
                source_filter = set(params[idx])
                idx += 1
            since_dt = None
            if "timestamp >= %s" in q:
                since_dt = params[idx]
                idx += 1
            limit = int(params[idx])
            matching = []
            for r in self.state.events.values():
                if r["privacy_tier"] not in allowed:
                    continue
                if source_filter is not None and r["source"] not in source_filter:
                    continue
                if since_dt is not None and _dt_le(r["timestamp"], since_dt) and r["timestamp"] != since_dt:
                    continue
                matching.append(r)
            matching.sort(key=lambda x: (x["timestamp"], x["ingested_at"]), reverse=True)
            sliced = matching[:limit]
            self.results = [
                (
                    r["id"],
                    r["source"],
                    r["event_type"],
                    r["timestamp"],
                    r["ingested_at"],
                    r["dedupe_hash"],
                    r["privacy_tier"],
                    r["domain_or_app"],
                    r["title"],
                    r["raw_payload"],
                    r["content_text"],
                    r["consolidated_at"],
                )
                for r in sliced
            ]
            self.rowcount = len(self.results)
            return

        # 8. UPDATE events SET consolidated_at = NOW() WHERE id = ANY(%s)
        if "UPDATE events" in q and "consolidated_at = NOW()" in q:
            id_list = params[0]
            target_ids = {str(item) for item in id_list}
            now_val = datetime.now(timezone.utc)
            updated_count = 0
            for eid_str, rec in self.state.events.items():
                if eid_str in target_ids and rec["consolidated_at"] is None:
                    rec["consolidated_at"] = now_val
                    updated_count += 1
            self.results = []
            self.rowcount = updated_count
            return

        # 9. INSERT INTO memories
        if "INSERT INTO memories" in q:
            (
                m_id,
                m_plane,
                m_tier,
                m_summary,
                m_detail,
                m_status,
                m_conf,
                m_emb,
                m_model,
                m_first_seen,
                m_last_seen,
                m_superseded,
            ) = params
            m_id_str = str(m_id)
            vec: list[float] | None = None
            if isinstance(m_emb, str):
                cleaned = m_emb.strip("[]")
                if cleaned:
                    vec = [float(x.strip()) for x in cleaned.split(",")]
            elif isinstance(m_emb, list):
                vec = [float(x) for x in m_emb]

            now_val = datetime.now(timezone.utc)
            self.state.memories[m_id_str] = {
                "id": UUID(m_id_str),
                "plane": m_plane,
                "privacy_tier": m_tier,
                "summary": m_summary,
                "detail": m_detail or "",
                "status": m_status,
                "confidence": float(m_conf),
                "embedding": vec,
                "embedding_model": m_model,
                "first_seen_at": m_first_seen or now_val,
                "last_seen_at": m_last_seen or now_val,
                "superseded_by": UUID(str(m_superseded)) if m_superseded else None,
                "created_at": now_val,
                "updated_at": now_val,
            }
            self.results = []
            self.rowcount = 1
            return

        # 10. UPDATE memories SET status = 'outdated'
        if "UPDATE memories" in q and "status = 'outdated'" in q:
            new_id, old_id = params[0], params[1]
            old_id_str = str(old_id)
            if old_id_str in self.state.memories:
                self.state.memories[old_id_str]["status"] = "outdated"
                self.state.memories[old_id_str]["superseded_by"] = UUID(str(new_id))
                self.state.memories[old_id_str]["updated_at"] = datetime.now(timezone.utc)
            self.results = []
            self.rowcount = 1
            return

        # 11a. SELECT FROM memories with pgvector cosine similarity
        if "FROM memories" in q and "embedding <=>" in q:
            emb_param = params[0]
            allowed_tiers = params[1]
            status_filter = None
            as_of_val = None
            param_idx = 2
            if "AND status = %s" in q:
                status_filter = params[param_idx]
                param_idx += 1
            if "AND first_seen_at <= %s" in q:
                as_of_val = params[param_idx]
                param_idx += 1
            limit = params[-1]

            q_vec = None
            if isinstance(emb_param, str):
                cleaned = emb_param.strip("[]")
                if cleaned:
                    q_vec = [float(x.strip()) for x in cleaned.split(",")]
            elif isinstance(emb_param, list):
                q_vec = [float(x) for x in emb_param]

            scored: list[tuple[dict[str, Any], float]] = []
            for m in self.state.memories.values():
                if m["privacy_tier"] in allowed_tiers:
                    if status_filter is None or m["status"] == status_filter:
                        if as_of_val is None or _dt_le(m.get("first_seen_at"), as_of_val):
                            if m["embedding"] is not None and q_vec is not None:
                                sim = _calc_cosine_similarity(q_vec, m["embedding"])
                                scored.append((m, sim))
            scored.sort(key=lambda x: x[1], reverse=True)
            sliced = scored[:limit]
            self.results = [
                (
                    m["id"],
                    m["plane"],
                    m["privacy_tier"],
                    m["summary"],
                    m["detail"],
                    m["status"],
                    m["confidence"],
                    m["embedding"],
                    m["embedding_model"],
                    m["first_seen_at"],
                    m["last_seen_at"],
                    m["superseded_by"],
                    score,
                )
                for m, score in sliced
            ]
            self.rowcount = len(self.results)
            return

        # 11b. SELECT FROM memories with ts_rank / tsv @@
        if "FROM memories" in q and ("ts_rank" in q or "tsv @@" in q):
            query_text = params[0]
            allowed_tiers = params[1]
            status_filter = None
            as_of_val = None
            param_idx = 3
            if "AND status = %s" in q:
                status_filter = params[param_idx]
                param_idx += 1
            if "AND first_seen_at <= %s" in q:
                as_of_val = params[param_idx]
                param_idx += 1
            limit = params[-1]

            q_tokens = [t.lower() for t in re.findall(r"\b\w+\b", str(query_text)) if t.strip()]
            scored_fts: list[tuple[dict[str, Any], float]] = []
            for m in self.state.memories.values():
                if m["privacy_tier"] in allowed_tiers:
                    if status_filter is None or m["status"] == status_filter:
                        if as_of_val is None or _dt_le(m.get("first_seen_at"), as_of_val):
                            text = f"{m['summary']} {m['detail']}"
                            rank = _calc_token_overlap_rank(q_tokens, text)
                            if rank > 0:
                                scored_fts.append((m, rank))
            scored_fts.sort(key=lambda x: x[1], reverse=True)
            sliced = scored_fts[:limit]
            self.results = [
                (
                    m["id"],
                    m["plane"],
                    m["privacy_tier"],
                    m["summary"],
                    m["detail"],
                    m["status"],
                    m["confidence"],
                    m["embedding"],
                    m["embedding_model"],
                    m["first_seen_at"],
                    m["last_seen_at"],
                    m["superseded_by"],
                    score,
                )
                for m, score in sliced
            ]
            self.rowcount = len(self.results)
            return

        # 11c. SELECT FROM memories (generic)
        if "FROM memories" in q and "SELECT" in q and "COUNT(*)" not in q and "LEFT JOIN" not in q:
            allowed_tiers = params[0]
            status_filter = None
            plane_filter = None
            param_idx = 1
            if "AND status = %s" in q:
                status_filter = params[param_idx]
                param_idx += 1
            if "AND plane = %s" in q:
                plane_filter = params[param_idx]
                param_idx += 1
            limit = params[param_idx] if param_idx < len(params) else 100

            matching = [
                m
                for m in self.state.memories.values()
                if m["privacy_tier"] in allowed_tiers
                and (status_filter is None or m["status"] == status_filter)
                and (plane_filter is None or m["plane"] == plane_filter)
            ]
            matching.sort(key=lambda x: (x["last_seen_at"], x["created_at"]), reverse=True)
            sliced = matching[:limit]
            self.results = [
                (
                    m["id"],
                    m["plane"],
                    m["privacy_tier"],
                    m["summary"],
                    m["detail"],
                    m["status"],
                    m["confidence"],
                    m["embedding"],
                    m["embedding_model"],
                    m["first_seen_at"],
                    m["last_seen_at"],
                    m["superseded_by"],
                )
                for m in sliced
            ]
            self.rowcount = len(self.results)
            return

        # 12. INSERT INTO memory_evidence
        if "INSERT INTO memory_evidence" in q:
            ev_id, mem_id, event_id = params[0], params[1], params[2]
            self.state.memory_evidence.append({
                "id": UUID(str(ev_id)),
                "memory_id": UUID(str(mem_id)),
                "event_id": UUID(str(event_id)),
                "relation": "supports",
                "weight": 1.0,
                "created_at": datetime.now(timezone.utc),
            })
            self.results = []
            self.rowcount = 1
            return

        # 12b. SELECT FROM memory_evidence
        if "FROM memory_evidence" in q:
            target_mem_id = str(params[0]) if params else None
            matching = [
                e for e in self.state.memory_evidence
                if target_mem_id is None or str(e["memory_id"]) == target_mem_id
            ]
            self.results = [(e["event_id"],) for e in matching]
            self.rowcount = len(self.results)
            return

        # 13. INSERT INTO intent_hypotheses
        if "INSERT INTO intent_hypotheses" in q:
            (
                i_id,
                i_title,
                i_goal,
                i_tier,
                i_status,
                i_conf,
                i_sup,
                i_contra,
                i_entities,
                i_first_obs,
                i_last_obs,
                i_reassess,
                i_feedback,
            ) = params
            i_id_str = str(i_id)

            if isinstance(i_sup, str):
                try:
                    sup_list = json.loads(i_sup)
                except Exception:
                    sup_list = []
            elif hasattr(i_sup, "obj"):
                sup_list = i_sup.obj
            else:
                sup_list = i_sup

            if isinstance(i_contra, str):
                try:
                    contra_list = json.loads(i_contra)
                except Exception:
                    contra_list = []
            elif hasattr(i_contra, "obj"):
                contra_list = i_contra.obj
            else:
                contra_list = i_contra

            now_val = datetime.now(timezone.utc)
            self.state.intent_hypotheses[i_id_str] = {
                "id": UUID(i_id_str),
                "title": i_title,
                "latent_goal": i_goal,
                "privacy_tier": i_tier,
                "status": i_status,
                "confidence": float(i_conf),
                "supporting_evidence": sup_list or [],
                "contradictory_evidence": contra_list or [],
                "related_entities": list(i_entities or []),
                "first_observed_at": i_first_obs or now_val,
                "last_observed_at": i_last_obs or now_val,
                "reassessment_date": i_reassess,
                "user_feedback_note": i_feedback or "",
                "created_at": now_val,
                "updated_at": now_val,
            }
            self.results = []
            self.rowcount = 1
            return

        # 14. SELECT FROM intent_hypotheses
        if "FROM intent_hypotheses" in q and "DELETE" not in q:
            if "title ILIKE" in q:
                needle = params[0].replace("%", "").lower()
                matched = []
                for iid, ih in self.state.intent_hypotheses.items():
                    if (
                        needle in ih.get("title", "").lower()
                        or needle in ih.get("latent_goal", "").lower()
                        or needle in ih.get("user_feedback_note", "").lower()
                        or needle in str(ih.get("supporting_evidence", "")).lower()
                        or needle in str(ih.get("contradictory_evidence", "")).lower()
                    ):
                        matched.append((iid,))
                self.results = matched
                self.rowcount = len(matched)
                return
            elif "WHERE id = %s" in q:
                target_id = str(params[0])
                if target_id in self.state.intent_hypotheses:
                    i = self.state.intent_hypotheses[target_id]
                    self.results = [self._intent_to_tuple(i)]
                else:
                    self.results = []
            elif "WHERE LOWER(title) = LOWER(%s)" in q:
                t_lower = params[0].strip().lower()
                matches = [
                    i
                    for i in self.state.intent_hypotheses.values()
                    if i["title"].strip().lower() == t_lower
                ]
                self.results = [self._intent_to_tuple(matches[0])] if matches else []
            elif "WHERE privacy_tier = ANY(%s)" in q:
                allowed_tiers = params[0]
                status_list = None
                param_idx = 1
                if "AND status = ANY(%s)" in q:
                    status_list = params[param_idx]
                    param_idx += 1
                limit = params[param_idx] if param_idx < len(params) else None
                matches = [
                    i
                    for i in self.state.intent_hypotheses.values()
                    if i["privacy_tier"] in allowed_tiers
                    and (status_list is None or i["status"] in status_list)
                ]
                matches.sort(key=lambda x: (x["confidence"], x["last_observed_at"]), reverse=True)
                if limit is not None:
                    matches = matches[:limit]
                self.results = [self._intent_to_tuple(i) for i in matches]
            else:
                self.results = [self._intent_to_tuple(i) for i in self.state.intent_hypotheses.values()]

            self.rowcount = len(self.results)
            return

        # 15. INSERT INTO open_loops
        if "INSERT INTO open_loops" in q:
            (
                o_id,
                o_intent_id,
                o_watch_type,
                o_query,
                o_criteria,
                o_cadence,
                o_last_chk,
                o_next_chk,
                o_hash,
                o_cooldown,
                o_status,
            ) = params
            o_id_str = str(o_id)
            now_val = datetime.now(timezone.utc)
            self.state.open_loops[o_id_str] = {
                "id": UUID(o_id_str),
                "intent_id": UUID(str(o_intent_id)) if o_intent_id else None,
                "watch_type": o_watch_type,
                "sanitized_query_or_url": o_query,
                "match_criteria": o_criteria or "",
                "cadence_hours": int(o_cadence),
                "last_checked_at": o_last_chk,
                "next_check_at": o_next_chk or now_val,
                "last_content_hash": o_hash or "",
                "quiet_cooldown_until": o_cooldown,
                "status": o_status,
                "created_at": now_val,
                "updated_at": now_val,
            }
            self.results = []
            self.rowcount = 1
            return

        # 16. SELECT FROM open_loops
        if "FROM open_loops" in q and "DELETE" not in q:
            if "sanitized_query_or_url ILIKE" in q:
                needle = params[0].replace("%", "").lower()
                intents = set(str(x) for x in (params[2] or []))
                matched_loops = []
                for lid, ol in self.state.open_loops.items():
                    if (
                        needle in ol.get("sanitized_query_or_url", "").lower()
                        or needle in ol.get("match_criteria", "").lower()
                        or str(ol.get("intent_id")) in intents
                    ):
                        matched_loops.append((lid,))
                self.results = matched_loops
                self.rowcount = len(matched_loops)
                return
            elif "intent_id::text = ANY" in q:
                intents = set(str(x) for x in (params[0] or []))
                matched_loops = [
                    (lid,) for lid, ol in self.state.open_loops.items()
                    if str(ol.get("intent_id")) in intents
                ]
                self.results = matched_loops
                self.rowcount = len(matched_loops)
                return
            elif "WHERE id = %s" in q:
                target_id = str(params[0])
                matching = [self.state.open_loops[target_id]] if target_id in self.state.open_loops else []
            elif "WHERE status = 'active' AND next_check_at <= %s" in q:
                cutoff = params[0]
                matching = [
                    l
                    for l in self.state.open_loops.values()
                    if l["status"] == "active" and _dt_le(l["next_check_at"], cutoff)
                ]
            else:
                status_filter = params[0] if "WHERE status = %s" in q else None
                matching = [
                    l
                    for l in self.state.open_loops.values()
                    if status_filter is None or l["status"] == status_filter
                ]
            matching.sort(key=lambda x: x["next_check_at"])
            self.results = [
                (
                    l["id"],
                    l["intent_id"],
                    l["watch_type"],
                    l["sanitized_query_or_url"],
                    l["match_criteria"],
                    l["cadence_hours"],
                    l["last_checked_at"],
                    l["next_check_at"],
                    l["last_content_hash"],
                    l["quiet_cooldown_until"],
                    l["status"],
                )
                for l in matching
            ]
            self.rowcount = len(self.results)
            return

        # 17. UPDATE open_loops ... WHERE id = %s
        if "UPDATE open_loops" in q and "WHERE id = %s" in q:
            target_id = str(params[-1])
            if target_id in self.state.open_loops:
                loop = self.state.open_loops[target_id]
                loop["last_checked_at"] = params[0]
                loop["next_check_at"] = params[1]
                idx = 2
                if "last_content_hash = %s" in q:
                    loop["last_content_hash"] = params[idx]
                    idx += 1
                if "quiet_cooldown_until = %s" in q:
                    loop["quiet_cooldown_until"] = params[idx]
                    idx += 1
                if "status = %s" in q:
                    loop["status"] = params[idx]
                    idx += 1
                loop["updated_at"] = datetime.now(timezone.utc)
                self.rowcount = 1
            else:
                self.rowcount = 0
            self.results = []
            return

        # 17b. UPDATE open_loops ... WHERE intent_id = %s
        if "UPDATE open_loops" in q and "WHERE intent_id = %s" in q:
            target_intent_id = str(params[-1])
            updated_count = 0
            for loop in self.state.open_loops.values():
                if loop["intent_id"] and str(loop["intent_id"]) == target_intent_id:
                    param_idx = 0
                    if "status = %s" in q:
                        loop["status"] = params[param_idx]
                        param_idx += 1
                    if "next_check_at = %s" in q:
                        loop["next_check_at"] = params[param_idx]
                        param_idx += 1
                    if "quiet_cooldown_until = %s" in q:
                        loop["quiet_cooldown_until"] = params[param_idx]
                        param_idx += 1
                    loop["updated_at"] = datetime.now(timezone.utc)
                    updated_count += 1
            self.results = []
            self.rowcount = updated_count
            return

        # 18. SELECT FROM learning_topics
        if "FROM learning_topics" in q and "DELETE" not in q:
            if "topic_slug ILIKE" in q:
                needle = params[0].replace("%", "").lower()
                matched = []
                for slug, t in self.state.learning_topics.items():
                    if (
                        needle in slug.lower()
                        or needle in t.get("concept_name", "").lower()
                        or needle in str(t.get("demonstrated_signals", "")).lower()
                        or needle in str(t.get("gaps", "")).lower()
                    ):
                        matched.append((slug,))
                self.results = matched
                self.rowcount = len(matched)
                return
            elif "WHERE topic_slug = %s" in q:
                slug = params[0]
                if slug in self.state.learning_topics:
                    t = self.state.learning_topics[slug]
                    self.results = [self._topic_to_tuple(t)]
                else:
                    self.results = []
            else:
                limit = params[0] if (params and isinstance(params[0], int)) else 50
                topics = list(self.state.learning_topics.values())
                topics.sort(key=lambda x: x["last_practiced_at"], reverse=True)
                self.results = [self._topic_to_tuple(t) for t in topics[:limit]]
            self.rowcount = len(self.results)
            return

        # 19. INSERT INTO learning_topics
        if "INSERT INTO learning_topics" in q:
            slug, name, mastery, sigs, gaps = params[0], params[1], params[2], params[3], params[4]
            now_val = datetime.now(timezone.utc)
            if isinstance(sigs, str):
                try:
                    sigs = json.loads(sigs)
                except Exception:
                    sigs = []
            elif hasattr(sigs, "obj"):
                sigs = sigs.obj

            if isinstance(gaps, str):
                try:
                    gaps = json.loads(gaps)
                except Exception:
                    gaps = []
            elif hasattr(gaps, "obj"):
                gaps = gaps.obj

            t_dict = {
                "topic_slug": slug,
                "concept_name": name,
                "mastery_estimate": float(mastery),
                "demonstrated_signals": sigs or [],
                "gaps": gaps or [],
                "last_practiced_at": now_val,
                "created_at": now_val,
                "updated_at": now_val,
            }
            self.state.learning_topics[slug] = t_dict
            self.results = [self._topic_to_tuple(t_dict)]
            self.rowcount = 1
            return

        # 20. UPDATE learning_topics
        if "UPDATE learning_topics" in q:
            name, mastery, sigs, gaps, slug = params[0], params[1], params[2], params[3], params[4]
            now_val = datetime.now(timezone.utc)
            if isinstance(sigs, str):
                try:
                    sigs = json.loads(sigs)
                except Exception:
                    sigs = []
            elif hasattr(sigs, "obj"):
                sigs = sigs.obj

            if isinstance(gaps, str):
                try:
                    gaps = json.loads(gaps)
                except Exception:
                    gaps = []
            elif hasattr(gaps, "obj"):
                gaps = gaps.obj

            if slug in self.state.learning_topics:
                t_dict = self.state.learning_topics[slug]
                t_dict["concept_name"] = name
                t_dict["mastery_estimate"] = float(mastery)
                t_dict["demonstrated_signals"] = sigs or []
                t_dict["gaps"] = gaps or []
                t_dict["last_practiced_at"] = now_val
                t_dict["updated_at"] = now_val
            else:
                t_dict = {
                    "topic_slug": slug,
                    "concept_name": name,
                    "mastery_estimate": float(mastery),
                    "demonstrated_signals": sigs or [],
                    "gaps": gaps or [],
                    "last_practiced_at": now_val,
                    "created_at": now_val,
                    "updated_at": now_val,
                }
                self.state.learning_topics[slug] = t_dict

            self.results = [self._topic_to_tuple(t_dict)]
            self.rowcount = 1
            return

        # 21. INSERT INTO world_claims
        if "INSERT INTO world_claims" in q:
            c_id, c_text, c_status, c_conf, c_url, c_pub_date, c_obs_ts, c_emb, c_model = params
            now_val = datetime.now(timezone.utc)
            c_id_str = str(c_id)
            vec = None
            if isinstance(c_emb, str):
                cleaned = c_emb.strip("[]")
                if cleaned:
                    vec = [float(x.strip()) for x in cleaned.split(",")]
            elif isinstance(c_emb, list):
                vec = [float(x) for x in c_emb]
            self.state.world_claims[c_id_str] = {
                "id": UUID(c_id_str),
                "claim_text": c_text,
                "verification_status": c_status,
                "confidence": float(c_conf),
                "source_url": c_url or "",
                "source_publication_date": c_pub_date,
                "observed_timestamp": c_obs_ts or now_val,
                "embedding": vec,
                "embedding_model": c_model or "nomic-embed-text",
                "created_at": now_val,
            }
            self.results = []
            self.rowcount = 1
            return

        # 22. INSERT INTO claim_evidence
        if "INSERT INTO claim_evidence" in q:
            ce_id, claim_id, event_id, text = params[0], params[1], params[2], params[3]
            self.state.claim_evidence.append({
                "id": UUID(str(ce_id)),
                "claim_id": UUID(str(claim_id)),
                "event_id": UUID(str(event_id)) if event_id else None,
                "evidence_text": text or "",
                "relation": "supports",
                "created_at": datetime.now(timezone.utc),
            })
            self.results = []
            self.rowcount = 1
            return

        # 23. SELECT FROM world_claims
        if "FROM world_claims" in q:
            as_of_val = None
            if "AND observed_timestamp <= %s" in q or "WHERE observed_timestamp <= %s" in q:
                for p in params:
                    if isinstance(p, datetime):
                        as_of_val = p
                        break

            if "embedding <=>" in q:
                emb_param = params[0]
                limit = params[-1]
                q_vec = None
                if isinstance(emb_param, str):
                    cleaned = emb_param.strip("[]")
                    if cleaned:
                        q_vec = [float(x.strip()) for x in cleaned.split(",")]
                elif isinstance(emb_param, list):
                    q_vec = [float(x) for x in emb_param]

                scored_wc: list[tuple[dict[str, Any], float]] = []
                for c in self.state.world_claims.values():
                    if as_of_val is None or _dt_le(c.get("observed_timestamp"), as_of_val):
                        if c["embedding"] is not None and q_vec is not None:
                            sim = _calc_cosine_similarity(q_vec, c["embedding"])
                            scored_wc.append((c, sim))
                scored_wc.sort(key=lambda x: x[1], reverse=True)
                self.results = [
                    (
                        c["id"],
                        c["claim_text"],
                        c["verification_status"],
                        c["confidence"],
                        c["source_url"],
                        c["source_publication_date"],
                        c["observed_timestamp"],
                        c["embedding"],
                        c["embedding_model"],
                        score,
                    )
                    for c, score in scored_wc[:limit]
                ]
                self.rowcount = len(self.results)
                return

            if "ts_rank" in q or "tsv @@" in q:
                query_text = params[0]
                limit = params[-1]
                q_tokens = [t.lower() for t in re.findall(r"\b\w+\b", str(query_text)) if t.strip()]
                scored_wc_fts: list[tuple[dict[str, Any], float]] = []
                for c in self.state.world_claims.values():
                    if as_of_val is None or _dt_le(c.get("observed_timestamp"), as_of_val):
                        rank = _calc_token_overlap_rank(q_tokens, c["claim_text"])
                        if rank > 0:
                            scored_wc_fts.append((c, rank))
                scored_wc_fts.sort(key=lambda x: x[1], reverse=True)
                self.results = [
                    (
                        c["id"],
                        c["claim_text"],
                        c["verification_status"],
                        c["confidence"],
                        c["source_url"],
                        c["source_publication_date"],
                        c["observed_timestamp"],
                        c["embedding"],
                        c["embedding_model"],
                        score,
                    )
                    for c, score in scored_wc_fts[:limit]
                ]
                self.rowcount = len(self.results)
                return

            limit = params[0] if params and isinstance(params[0], int) else (params[-1] if params and isinstance(params[-1], int) else 10)
            claims = [
                c for c in self.state.world_claims.values()
                if as_of_val is None or _dt_le(c.get("observed_timestamp"), as_of_val)
            ]
            claims.sort(key=lambda x: x["observed_timestamp"], reverse=True)
            self.results = [
                (
                    c["id"],
                    c["claim_text"],
                    c["verification_status"],
                    c["confidence"],
                    c["source_url"],
                    c["source_publication_date"],
                    c["observed_timestamp"],
                    c["embedding"],
                    c["embedding_model"],
                )
                for c in claims[:limit]
            ]
            self.rowcount = len(self.results)
            return

        # 23. INSERT INTO notifications
        if "INSERT INTO notifications" in q:
            (
                n_id,
                n_open_loop_id,
                n_intent_id,
                n_title,
                n_summary,
                n_evidence,
                n_status,
                n_created_at,
                n_acted_at,
            ) = params
            n_id_str = str(n_id)
            if isinstance(n_evidence, str):
                try:
                    ev_list = json.loads(n_evidence)
                except Exception:
                    ev_list = []
            elif isinstance(n_evidence, list):
                ev_list = n_evidence
            elif hasattr(n_evidence, "obj"):
                ev_list = list(n_evidence.obj) if isinstance(n_evidence.obj, (list, tuple)) else []
            elif hasattr(n_evidence, "adapted"):
                ev_list = n_evidence.adapted
            else:
                ev_list = []

            now_val = datetime.now(timezone.utc)
            self.state.notifications[n_id_str] = {
                "id": UUID(n_id_str),
                "open_loop_id": UUID(str(n_open_loop_id)) if n_open_loop_id else None,
                "intent_id": UUID(str(n_intent_id)) if n_intent_id else None,
                "title": n_title,
                "summary": n_summary,
                "evidence_urls": ev_list,
                "status": n_status,
                "created_at": n_created_at or now_val,
                "acted_at": n_acted_at,
            }
            self.results = []
            self.rowcount = 1
            return

        # 24. SELECT COUNT(*) FROM notifications
        if "COUNT(*)" in q and "FROM notifications" in q:
            if "WHERE created_at >= %s AND open_loop_id IS NOT NULL" in q:
                since = params[0]
                count = sum(
                    1
                    for n in self.state.notifications.values()
                    if n["open_loop_id"] is not None and _dt_ge(n["created_at"], since)
                )
            elif "WHERE created_at >= %s" in q:
                since = params[0]
                count = sum(
                    1
                    for n in self.state.notifications.values()
                    if _dt_ge(n["created_at"], since)
                )
            else:
                count = len(self.state.notifications)
            self.results = [(count,)]
            self.rowcount = 1
            return

        # 25. SELECT FROM notifications
        if "FROM notifications" in q and "COUNT(*)" not in q and "DELETE" not in q:
            if "title ILIKE" in q:
                needle = params[0].replace("%", "").lower()
                loops = set(str(x) for x in (params[3] or []))
                intents = set(str(x) for x in (params[4] or []))
                matched_notifs = []
                for nid, notif in self.state.notifications.items():
                    if (
                        needle in notif.get("title", "").lower()
                        or needle in notif.get("summary", "").lower()
                        or needle in str(notif.get("evidence_urls", "")).lower()
                        or str(notif.get("open_loop_id")) in loops
                        or str(notif.get("intent_id")) in intents
                    ):
                        matched_notifs.append((nid,))
                self.results = matched_notifs
                self.rowcount = len(matched_notifs)
                return
            elif "open_loop_id::text = ANY" in q:
                loops = set(str(x) for x in (params[0] or []))
                intents = set(str(x) for x in (params[1] or []))
                matched_notifs = [
                    (nid,) for nid, notif in self.state.notifications.items()
                    if str(notif.get("open_loop_id")) in loops or str(notif.get("intent_id")) in intents
                ]
                self.results = matched_notifs
                self.rowcount = len(matched_notifs)
                return
            elif "WHERE id = %s" in q:
                target_id = str(params[0])
                matching = [self.state.notifications[target_id]] if target_id in self.state.notifications else []
            else:
                matching = list(self.state.notifications.values())
                if "created_at >= %s" in q:
                    since = params[0]
                    matching = [n for n in matching if _dt_ge(n["created_at"], since)]
                if "status = %s" in q:
                    status_idx = 1 if "created_at >= %s" in q else 0
                    stat = params[status_idx]
                    matching = [n for n in matching if n["status"] == stat]
                limit = params[-1] if (params and isinstance(params[-1], int)) else 50
                matching.sort(key=lambda x: x["created_at"], reverse=True)
                matching = matching[:limit]

            self.results = [self._notification_to_tuple(n) for n in matching]
            self.rowcount = len(self.results)
            return

        # 26. UPDATE notifications
        if "UPDATE notifications" in q and "WHERE id = %s" in q:
            stat = params[0]
            target_id = str(params[1])
            if target_id in self.state.notifications:
                self.state.notifications[target_id]["status"] = stat
                self.state.notifications[target_id]["acted_at"] = datetime.now(timezone.utc)
                self.rowcount = 1
            else:
                self.rowcount = 0
            self.results = []
            return

        # 27. SELECT COUNT(*) FROM action_proposals
        if "COUNT(*)" in q and "FROM action_proposals" in q:
            self.results = [(len(self.state.action_proposals),)]
            self.rowcount = 1
            return

        # 28. INSERT INTO audit_logs
        if "INSERT INTO audit_logs" in q:
            log_id = params[0]
            prop_id = params[1]
            actor = params[2]
            action = params[3]
            raw_details = getattr(params[4], "obj", params[4])
            det = raw_details if isinstance(raw_details, dict) else (json.loads(raw_details) if isinstance(raw_details, str) else {})
            entry = {
                "id": log_id,
                "action_proposal_id": prop_id,
                "actor": actor,
                "action": action,
                "details": det,
                "created_at": datetime.now(timezone.utc),
            }
            self.state.audit_logs.append(entry)
            self.results = [(str(log_id),)]
            self.rowcount = 1
            return

        # 29. SELECT ... FROM audit_logs
        if "FROM audit_logs" in q and "SELECT" in q:
            logs = list(self.state.audit_logs)
            if "WHERE action = %s" in q:
                act = params[0]
                logs = [l for l in logs if l["action"] == act]
            logs.sort(key=lambda x: x["created_at"], reverse=True)
            limit = params[-1] if (params and isinstance(params[-1], int)) else 50
            logs = logs[:limit]
            self.results = [self._audit_log_to_tuple(l) for l in logs]
            self.rowcount = len(self.results)
            return

        # 30. INSERT INTO action_proposals
        if "INSERT INTO action_proposals" in q:
            p_id = str(params[0])
            raw_payload = getattr(params[8], "obj", params[8])
            payload = raw_payload if isinstance(raw_payload, dict) else (json.loads(raw_payload) if isinstance(raw_payload, str) else {})
            prop = {
                "id": params[0],
                "action_type": params[1],
                "source_trusted": params[2],
                "target_scope": params[3],
                "classification": params[4],
                "policy_rule_reason": params[5],
                "client_target": params[6],
                "status": params[7],
                "payload": payload,
                "created_at": params[9],
                "resolved_at": params[10],
            }
            self.state.action_proposals[p_id] = prop
            self.results = [self._action_proposal_to_tuple(prop)]
            self.rowcount = 1
            return

        # 31. SELECT ... FROM action_proposals WHERE status = 'pending_approval'
        if "FROM action_proposals" in q and "status = 'pending_approval'" in q:
            limit = params[0] if params else 50
            matching = [p for p in self.state.action_proposals.values() if p["status"] == "pending_approval"]
            matching.sort(key=lambda x: x["created_at"])
            self.results = [self._action_proposal_to_tuple(p) for p in matching[:limit]]
            self.rowcount = len(self.results)
            return

        # 32. SELECT ... FROM action_proposals WHERE id = %s
        if "FROM action_proposals" in q and "WHERE id = %s" in q:
            p_id = str(params[0])
            if p_id in self.state.action_proposals:
                self.results = [self._action_proposal_to_tuple(self.state.action_proposals[p_id])]
                self.rowcount = 1
            else:
                self.results = []
                self.rowcount = 0
            return

        # 33. UPDATE action_proposals
        if "UPDATE action_proposals" in q:
            stat = params[0]
            res_at = params[1]
            p_id = str(params[2])
            if p_id in self.state.action_proposals:
                self.state.action_proposals[p_id]["status"] = stat
                self.state.action_proposals[p_id]["resolved_at"] = res_at
                self.results = [self._action_proposal_to_tuple(self.state.action_proposals[p_id])]
                self.rowcount = 1
            else:
                self.results = []
                self.rowcount = 0
            return

        # 34. SELECT COUNT(*) FROM memories
        if "COUNT(*)" in q and "FROM memories" in q:
            if "WHERE status = %s" in q:
                stat = params[0]
                count = sum(1 for m in self.state.memories.values() if m["status"] == stat)
            else:
                count = len(self.state.memories)
            self.results = [(count,)]
            self.rowcount = 1
            return

        # 35. SELECT COUNT(*) FROM events
        if "COUNT(*)" in q and "FROM events" in q:
            self.results = [(len(self.state.events),)]
            self.rowcount = 1
            return

        # 36. SELECT ... FROM source_permissions
        if "FROM source_permissions" in q and "SELECT" in q:
            if "WHERE source = %s" in q:
                src = params[0]
                if src in self.state.source_permissions:
                    sp = self.state.source_permissions[src]
                    self.results = [
                        (sp["source"], sp["allowed"], sp["paused"], sp["default_privacy_tier"], sp["retention_days"], sp["updated_at"])
                    ]
                else:
                    self.results = []
            else:
                self.results = [
                    (sp["source"], sp["allowed"], sp["paused"], sp["default_privacy_tier"], sp["retention_days"], sp["updated_at"])
                    for sp in sorted(self.state.source_permissions.values(), key=lambda x: x["source"])
                ]
            self.rowcount = len(self.results)
            return

        # 37. Cascading forget SELECT helpers
        if "SELECT id FROM events" in q and "domain_or_app ILIKE" in q:
            needle = params[0].replace("%", "").lower()
            matched = []
            for eid, ev in self.state.events.items():
                if (
                    needle in ev.get("domain_or_app", "").lower()
                    or needle in ev.get("content_text", "").lower()
                    or needle in ev.get("title", "").lower()
                    or needle in str(ev.get("raw_payload", "")).lower()
                ):
                    matched.append((eid,))
            self.results = matched
            self.rowcount = len(matched)
            return

        if "SELECT id FROM events" in q and "timestamp >=" in q:
            start_dt, end_dt = params[0], params[1]
            matched = []
            for eid, ev in self.state.events.items():
                ts = ev["timestamp"]
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if _dt_ge(ts, start_dt) and _dt_le(ts, end_dt):
                    matched.append((eid,))
            self.results = matched
            self.rowcount = len(matched)
            return

        if "SELECT event_id FROM memory_evidence WHERE memory_id = %s" in q:
            target_mid = str(params[0])
            eids = [(me["event_id"],) for me in self.state.memory_evidence if str(me["memory_id"]) == target_mid]
            self.results = eids
            self.rowcount = len(eids)
            return

        if "FROM memories m" in q and "LEFT JOIN memory_evidence me" in q:
            del_eids = set(str(x) for x in (params[0] or []))
            matched_mids = set()
            for me in self.state.memory_evidence:
                if str(me.get("event_id")) in del_eids:
                    matched_mids.add(str(me["memory_id"]))
            if len(params) >= 3 and isinstance(params[1], str) and "%" in params[1]:
                needle = params[1].replace("%", "").lower()
                for mid, mem in self.state.memories.items():
                    if needle in mem.get("summary", "").lower() or needle in mem.get("detail", "").lower():
                        matched_mids.add(mid)
            elif len(params) >= 3 and isinstance(params[1], datetime):
                s_dt, e_dt = params[1], params[2]
                for mid, mem in self.state.memories.items():
                    fs = mem.get("first_seen_at")
                    if fs and _dt_ge(fs, s_dt) and _dt_le(fs, e_dt):
                        matched_mids.add(mid)
            self.results = [(mid,) for mid in matched_mids]
            self.rowcount = len(self.results)
            return

        if "FROM world_claims wc" in q and "LEFT JOIN claim_evidence ce" in q:
            del_eids = set(str(x) for x in (params[-1] or []))
            matched_cids = set()
            for ce in self.state.claim_evidence:
                if str(ce.get("event_id")) in del_eids:
                    matched_cids.add(str(ce["claim_id"]))
            if isinstance(params[0], str) and "%" in params[0]:
                needle = params[0].replace("%", "").lower()
                for cid, wc in self.state.world_claims.items():
                    if needle in wc.get("source_url", "").lower() or needle in wc.get("claim_text", "").lower():
                        matched_cids.add(cid)
            elif isinstance(params[0], datetime):
                s_dt, e_dt = params[0], params[1]
                for cid, wc in self.state.world_claims.items():
                    ot = wc.get("observed_timestamp")
                    if ot and _dt_ge(ot, s_dt) and _dt_le(ot, e_dt):
                        matched_cids.add(cid)
            self.results = [(cid,) for cid in matched_cids]
            self.rowcount = len(self.results)
            return

        if "FROM claim_evidence" in q and "event_id::text = ANY" in q:
            del_eids = set(str(x) for x in (params[0] or []))
            cids = list({str(ce["claim_id"]) for ce in self.state.claim_evidence if str(ce.get("event_id")) in del_eids})
            self.results = [(cid,) for cid in cids]
            self.rowcount = len(self.results)
            return

        if "SELECT id FROM intent_hypotheses" in q and "title ILIKE" in q:
            needle = params[0].replace("%", "").lower()
            matched = []
            for iid, ih in self.state.intent_hypotheses.items():
                if (
                    needle in ih.get("title", "").lower()
                    or needle in ih.get("latent_goal", "").lower()
                    or needle in ih.get("user_feedback_note", "").lower()
                    or needle in str(ih.get("supporting_evidence", "")).lower()
                    or needle in str(ih.get("contradictory_evidence", "")).lower()
                ):
                    matched.append((iid,))
            self.results = matched
            self.rowcount = len(matched)
            return

        if "SELECT id FROM open_loops" in q:
            matched = []
            if "sanitized_query_or_url ILIKE" in q:
                needle = params[0].replace("%", "").lower()
                intents = set(str(x) for x in (params[2] or []))
                for lid, ol in self.state.open_loops.items():
                    if (
                        needle in ol.get("sanitized_query_or_url", "").lower()
                        or needle in ol.get("match_criteria", "").lower()
                        or str(ol.get("intent_id")) in intents
                    ):
                        matched.append((lid,))
            elif "intent_id::text = ANY" in q:
                intents = set(str(x) for x in (params[0] or []))
                for lid, ol in self.state.open_loops.items():
                    if str(ol.get("intent_id")) in intents:
                        matched.append((lid,))
            self.results = matched
            self.rowcount = len(matched)
            return

        if "SELECT id FROM notifications" in q:
            matched = []
            if "title ILIKE" in q:
                needle = params[0].replace("%", "").lower()
                loops = set(str(x) for x in (params[3] or []))
                intents = set(str(x) for x in (params[4] or []))
                for nid, notif in self.state.notifications.items():
                    if (
                        needle in notif.get("title", "").lower()
                        or needle in notif.get("summary", "").lower()
                        or needle in str(notif.get("evidence_urls", "")).lower()
                        or str(notif.get("open_loop_id")) in loops
                        or str(notif.get("intent_id")) in intents
                    ):
                        matched.append((nid,))
            elif "open_loop_id::text = ANY" in q:
                loops = set(str(x) for x in (params[0] or []))
                intents = set(str(x) for x in (params[1] or []))
                for nid, notif in self.state.notifications.items():
                    if str(notif.get("open_loop_id")) in loops or str(notif.get("intent_id")) in intents:
                        matched.append((nid,))
            self.results = matched
            self.rowcount = len(matched)
            return

        if "SELECT topic_slug FROM learning_topics" in q and "topic_slug ILIKE" in q:
            needle = params[0].replace("%", "").lower()
            matched = []
            for slug, t in self.state.learning_topics.items():
                if (
                    needle in slug.lower()
                    or needle in t.get("concept_name", "").lower()
                    or needle in str(t.get("demonstrated_signals", "")).lower()
                    or needle in str(t.get("gaps", "")).lower()
                ):
                    matched.append((slug,))
            self.results = matched
            self.rowcount = len(matched)
            return

        # 38. Cascading forget DELETE helpers
        if "DELETE FROM notifications WHERE id::text = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = sum(1 for tid in targets if tid in self.state.notifications)
            for tid in targets:
                self.state.notifications.pop(tid, None)
            self.rowcount = del_count
            self.results = []
            return

        if "DELETE FROM open_loops WHERE id::text = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = sum(1 for tid in targets if tid in self.state.open_loops)
            for tid in targets:
                self.state.open_loops.pop(tid, None)
            self.rowcount = del_count
            self.results = []
            return

        if "DELETE FROM intent_hypotheses WHERE id::text = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = sum(1 for tid in targets if tid in self.state.intent_hypotheses)
            for tid in targets:
                self.state.intent_hypotheses.pop(tid, None)
            self.rowcount = del_count
            self.results = []
            return

        if "DELETE FROM claim_evidence" in q:
            cids = set(str(x) for x in (params[0] or []))
            eids = set(str(x) for x in (params[1] or []))
            initial = len(self.state.claim_evidence)
            self.state.claim_evidence = [
                ce for ce in self.state.claim_evidence
                if str(ce.get("claim_id")) not in cids and str(ce.get("event_id")) not in eids
            ]
            self.rowcount = initial - len(self.state.claim_evidence)
            self.results = []
            return

        if "DELETE FROM world_claims WHERE id::text = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = sum(1 for tid in targets if tid in self.state.world_claims)
            for tid in targets:
                self.state.world_claims.pop(tid, None)
            self.rowcount = del_count
            self.results = []
            return

        if "DELETE FROM memory_evidence" in q:
            mids = set(str(x) for x in (params[0] or []))
            eids = set(str(x) for x in (params[1] or []))
            initial = len(self.state.memory_evidence)
            self.state.memory_evidence = [
                me for me in self.state.memory_evidence
                if str(me.get("memory_id")) not in mids and str(me.get("event_id")) not in eids
            ]
            self.rowcount = initial - len(self.state.memory_evidence)
            self.results = []
            return

        if "DELETE FROM memories WHERE id::text = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = sum(1 for tid in targets if tid in self.state.memories)
            for tid in targets:
                self.state.memories.pop(tid, None)
            self.rowcount = del_count
            self.results = []
            return

        if "DELETE FROM learning_topics WHERE topic_slug = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = sum(1 for tid in targets if tid in self.state.learning_topics)
            for tid in targets:
                self.state.learning_topics.pop(tid, None)
            self.rowcount = del_count
            self.results = []
            return

        if "DELETE FROM events WHERE id::text = ANY" in q:
            targets = set(str(x) for x in (params[0] or []))
            del_count = 0
            for tid in targets:
                if tid in self.state.events:
                    ev = self.state.events.pop(tid)
                    h = ev.get("dedupe_hash")
                    if h and h in self.state.events_by_hash:
                        del self.state.events_by_hash[h]
                    del_count += 1
            self.rowcount = del_count
            self.results = []
            return

        # Fallback for unrecognized queries
        self.results = []
        self.rowcount = 0

    def _intent_to_tuple(self, i: dict[str, Any]) -> tuple[Any, ...]:
        return (
            i["id"],
            i["title"],
            i["latent_goal"],
            i["privacy_tier"],
            i["status"],
            i["confidence"],
            i["supporting_evidence"],
            i["contradictory_evidence"],
            i["related_entities"],
            i["first_observed_at"],
            i["last_observed_at"],
            i["reassessment_date"],
            i["user_feedback_note"],
        )

    def _topic_to_tuple(self, t: dict[str, Any]) -> tuple[Any, ...]:
        return (
            t["topic_slug"],
            t["concept_name"],
            t["mastery_estimate"],
            t["demonstrated_signals"],
            t["gaps"],
            t["last_practiced_at"],
            t["created_at"],
            t["updated_at"],
        )

    def _notification_to_tuple(self, n: dict[str, Any]) -> tuple[Any, ...]:
        return (
            n["id"],
            n["open_loop_id"],
            n["intent_id"],
            n["title"],
            n["summary"],
            n["evidence_urls"],
            n["status"],
            n["created_at"],
            n["acted_at"],
        )

    def _action_proposal_to_tuple(self, p: dict[str, Any]) -> tuple[Any, ...]:
        return (
            p["id"],
            p["action_type"],
            p["source_trusted"],
            p["target_scope"],
            p["classification"],
            p["policy_rule_reason"],
            p["client_target"],
            p["status"],
            p["payload"],
            p["created_at"],
            p["resolved_at"],
        )

    def _audit_log_to_tuple(self, a: dict[str, Any]) -> tuple[Any, ...]:
        return (
            a["id"],
            a["action_proposal_id"],
            a["actor"],
            a["action"],
            a["details"],
            a["created_at"],
        )


class _InMemoryConnection:
    """Connection double emulating psycopg Connection."""

    def __init__(self, state: _InMemoryDatabaseState) -> None:
        self.state = state

    def __enter__(self) -> "_InMemoryConnection":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        pass

    def cursor(self) -> _InMemoryCursor:
        return _InMemoryCursor(self.state)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    @contextmanager
    def transaction(self) -> Generator["_InMemoryConnection", None, None]:
        yield self


def create_in_memory_connection_factory() -> Callable[[], _InMemoryConnection]:
    """Creates a connection factory sharing a single in-memory database state."""
    state = _InMemoryDatabaseState()

    def factory() -> _InMemoryConnection:
        return _InMemoryConnection(state)

    return factory
