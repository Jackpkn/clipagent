"""Canonical PostgreSQL memory store for PIME Brain."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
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
from pime_brain.models import EventIn, EventRecord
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
                # 1. Ensure foreign key in sources
                cur.execute(
                    """
                    INSERT INTO sources (source, description)
                    VALUES (%s, %s)
                    ON CONFLICT (source) DO NOTHING;
                    """,
                    (source, description),
                )
                # 2. Upsert source permissions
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
                # 1. Query source permissions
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

                # 2. Scrub secrets from content and payload BEFORE computing dedupe_hash
                resolved_tier = resolve_privacy_tier(event, default_tier)
                scrubbed_title = scrub_secrets(event.title)
                scrubbed_content = scrub_secrets(event.content_text)
                scrubbed_payload = scrub_payload(event.raw_payload)

                # 3. Compute dedupe hash on scrubbed content
                scrubbed_event_in = event.model_copy(
                    update={
                        "title": scrubbed_title,
                        "content_text": scrubbed_content,
                        "raw_payload": scrubbed_payload,
                        "privacy_tier": resolved_tier,
                    }
                )
                dedupe_hash = compute_dedupe_hash(scrubbed_event_in)

                # 4. If source is not allowed or paused, drop ingestion cleanly returning record stub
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

                # 5. Persist to Postgres with ON CONFLICT (dedupe_hash) DO NOTHING
                event_id = uuid4()
                now_utc = datetime.now(timezone.utc)
                payload_param = Jsonb(scrubbed_payload) if Jsonb is not None else json.dumps(scrubbed_payload)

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

                # Duplicate detected: fetch existing record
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

                # Fallback record stub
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
                # Conflict on dedupe_hash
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

        # Fallback for unrecognized queries
        self.results = []
        self.rowcount = 0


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
