"""Tests for System 1 Ingestion Gate, Secret Scrubber, and Postgres Memory Store."""

from datetime import datetime, timezone
from pathlib import Path
import socket
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4
import pytest

from pime_brain.config import BrainConfig, load_config
from pime_brain.models import EventIn, EventRecord
from pime_brain.scrubber import (
    compute_dedupe_hash,
    resolve_privacy_tier,
    scrub_payload,
    scrub_secrets,
)
from pime_brain.db import (
    PostgresMemoryStore,
    create_in_memory_connection_factory,
)


def is_postgres_connectable(host: str = "127.0.0.1", port: int = 5433) -> bool:
    """Helper to check whether PostgreSQL on 127.0.0.1:5433 can be reached."""
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except (OSError, PermissionError):
        return False


# ============================================================================
# Scrubber Unit Tests
# ============================================================================


def test_scrub_secrets_masks_api_keys():
    """Verify various vendor API keys are masked."""
    test_cases = [
        ("sk-proj-abc123def456ghi789jkl012mno345pqr", "OpenAI project key"),
        ("sk-ant-api03-abcdefghijklmnopqrstuvwxyz1234567890", "Anthropic API key"),
        ("sk-1234567890abcdef1234567890abcdef", "OpenAI standard key"),
        ("ghp_1234567890abcdef1234567890abcdef1234", "GitHub PAT"),
        ("gho_1234567890abcdef1234567890abcdef1234", "GitHub OAuth"),
        ("AKIAIOSFODNN7EXAMPLE", "AWS Access Key ID"),
        ("AIzaSyD-1234567890abcdef_ghijklmnopqr", "Google API Key"),
        ("xoxb-1234567890-1234567890123-abcdefghijklmnopqrstuvwx", "Slack bot token"),
    ]

    for secret, desc in test_cases:
        sample_text = f"User noted key {secret} for {desc}."
        scrubbed = scrub_secrets(sample_text)
        assert secret not in scrubbed, f"Secret not scrubbed: {desc} ({secret})"
        assert "REDACTED" in scrubbed


def test_scrub_secrets_masks_bearer_and_auth_headers():
    """Verify Bearer tokens and Authorization headers are masked."""
    token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.e30.t-IDcSemACt8x4iTMCda8Yhe3iZaWbvV5XKSTbuAn0M"
    raw = f"Authorization: Bearer {token}"
    scrubbed = scrub_secrets(raw)
    assert token not in scrubbed
    assert "Bearer [REDACTED]" in scrubbed

    raw_lower = f"bearer {token}"
    scrubbed_lower = scrub_secrets(raw_lower)
    assert token not in scrubbed_lower
    assert "[REDACTED]" in scrubbed_lower


def test_scrub_secrets_preserves_bearer_phrases():
    """Verify standard English phrases with 'bearer' are preserved while real tokens are masked."""
    phrases = [
        "Bearer of bad news attended the debriefing.",
        "They redeemed a bearer bond at the treasury.",
        "The bearer of gifts brought fruit.",
    ]
    for p in phrases:
        assert scrub_secrets(p) == p

    # Real tokens (>=8 chars) must still be redacted
    token_text = "Authorization: Bearer secret_token_value_123"
    assert "Bearer [REDACTED]" in scrub_secrets(token_text)
    assert "secret_token_value_123" not in scrub_secrets(token_text)


def test_scrub_secrets_masks_url_passwords():
    """Verify embedded passwords in URLs are replaced with [REDACTED]."""
    url1 = "https://user:secretpass123@db.example.com:5432/mydb"
    scrubbed1 = scrub_secrets(url1)
    assert "secretpass123" not in scrubbed1
    assert "user:" not in scrubbed1
    assert scrubbed1 == "https://[REDACTED]@db.example.com:5432/mydb"

    url2 = "https://alice:p%40ssword@api.service.io/v1/data?query=test"
    scrubbed2 = scrub_secrets(url2)
    assert "p%40ssword" not in scrubbed2
    assert scrubbed2 == "https://[REDACTED]@api.service.io/v1/data?query=test"


def test_scrub_secrets_masks_non_http_uri_passwords():
    """Verify connection URIs across non-HTTP schemes are masked and email addresses are preserved."""
    test_uris = [
        ("postgresql://user:secretpass123@localhost:5432/pime_db", "postgresql://[REDACTED]@localhost:5432/pime_db"),
        ("postgres://admin:pwd987@db.internal:5433/prod", "postgres://[REDACTED]@db.internal:5433/prod"),
        ("redis://:redispass456@redis.internal:6379/0", "redis://[REDACTED]@redis.internal:6379/0"),
        ("mongodb://mongo_user:mongopass@cluster0.mongodb.net/app", "mongodb://[REDACTED]@cluster0.mongodb.net/app"),
        ("mysql://root:toor@127.0.0.1:3306/sys", "mysql://[REDACTED]@127.0.0.1:3306/sys"),
    ]
    for raw_uri, expected in test_uris:
        sample = f"Executing: connect --uri {raw_uri} --timeout 5"
        scrubbed = scrub_secrets(sample)
        assert expected in scrubbed
        assert "secretpass123" not in scrubbed
        assert "pwd987" not in scrubbed
        assert "redispass456" not in scrubbed
        assert "mongopass" not in scrubbed
        assert "toor" not in scrubbed

    # Normal email addresses must not be matched or corrupted
    emails = "Contact support@example.com or user.name+tag@domain.co.uk for help."
    assert scrub_secrets(emails) == emails


def test_scrub_secrets_masks_dotenv_lines():
    """Verify .env lines with secrets are masked."""
    env_content = (
        "PORT=8080\n"
        "API_KEY=sk-proj-supersecret1234567890\n"
        "SECRET='my-jwt-secret-val'\n"
        'PASSWORD="db_password_456"\n'
        "TOKEN=ghp_abcdefghijklmnopqrstuvwxyz1234567890\n"
        "DATABASE_URL=postgresql://user:pass@localhost:5432/db\n"
        "export SECRET_KEY=session_secret_789\n"
        "APP_NAME=PIME\n"
    )
    scrubbed = scrub_secrets(env_content)
    assert "sk-proj-supersecret1234567890" not in scrubbed
    assert "my-jwt-secret-val" not in scrubbed
    assert "db_password_456" not in scrubbed
    assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in scrubbed
    assert "pass@" not in scrubbed
    assert "session_secret_789" not in scrubbed

    # Non-sensitive lines remain intact
    assert "PORT=8080" in scrubbed
    assert "APP_NAME=PIME" in scrubbed
    assert "API_KEY=[REDACTED]" in scrubbed
    assert "PASSWORD=[REDACTED]" in scrubbed


def test_scrub_secrets_masks_pem_private_keys():
    """Verify PEM format private keys are replaced with [REDACTED_PRIVATE_KEY]."""
    pem_rsa = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA0Yd2v7fL4f4Jk3n1v...sample...\n"
        "9f8g7h6j5k4l3m2n1b0v...\n"
        "-----END RSA PRIVATE KEY-----"
    )
    text = f"Here is the server private key:\n{pem_rsa}\nSave it securely."
    scrubbed = scrub_secrets(text)
    assert "BEGIN RSA PRIVATE KEY" not in scrubbed
    assert "END RSA PRIVATE KEY" not in scrubbed
    assert "sample" not in scrubbed
    assert "[REDACTED_PRIVATE_KEY]" in scrubbed
    assert "Save it securely." in scrubbed


def test_scrub_secrets_preserves_safe_content():
    """Verify benign text and non-secret URLs are not corrupted."""
    text = (
        "Visited https://github.com/openai/tiktoken for token estimation.\n"
        "The key to personal intelligence is disciplined reflection.\n"
        "Discussion about secret sharing algorithms in cryptography.\n"
        "Terminal command: git status -s\n"
    )
    scrubbed = scrub_secrets(text)
    assert scrubbed == text


def test_scrub_payload_recursively_masks_strings_and_sensitive_keys():
    """Verify recursive payload scrubber scrubs nested values and sensitive keys."""
    raw = {
        "title": "Config check",
        "nested": {
            "auth": "Bearer eyJhbGciOiJIUzI1NiJ9.test.sig",
            "db": "https://root:toor@db.internal:5432/main",
            "password": "plain_password_123",
            "items": ["safe_string", "sk-proj-123456789012345678901234567890"],
        },
        "count": 42,
        "active": True,
    }
    scrubbed = scrub_payload(raw)

    assert scrubbed["title"] == "Config check"
    assert "eyJhbGci" not in scrubbed["nested"]["auth"]
    assert "toor" not in scrubbed["nested"]["db"]
    assert "plain_password_123" not in scrubbed["nested"]["password"]
    assert scrubbed["nested"]["password"] == "[REDACTED]"
    assert scrubbed["nested"]["items"][0] == "safe_string"
    assert "sk-proj-" not in scrubbed["nested"]["items"][1]
    assert scrubbed["count"] == 42
    assert scrubbed["active"] is True


def test_resolve_privacy_tier_explicit_and_defaults():
    """Verify privacy tier resolution honors explicit fields and applies source defaults."""
    # Explicit tier is respected
    e_explicit = EventIn(
        source="laptop_file",
        event_type="doc",
        privacy_tier="sanitized_cloud",
    )
    assert resolve_privacy_tier(e_explicit, source_default="local_only") == "sanitized_cloud"

    # Omitted privacy tier: sensitive personal sources default to local_only
    for sensitive_source in ("laptop_file", "terminal", "ai_chat", "tori_prompt"):
        e = EventIn(source=sensitive_source, event_type="activity")
        assert resolve_privacy_tier(e, source_default="sanitized_cloud") == "local_only"

    # browser_search / browser_visit: local_only unless source_default == sanitized_cloud
    e_search = EventIn(source="browser_search", event_type="query")
    assert resolve_privacy_tier(e_search, source_default=None) == "local_only"
    assert resolve_privacy_tier(e_search, source_default="local_only") == "local_only"
    assert resolve_privacy_tier(e_search, source_default="sanitized_cloud") == "sanitized_cloud"

    e_visit = EventIn(source="browser_visit", event_type="page_view")
    assert resolve_privacy_tier(e_visit, source_default=None) == "local_only"
    assert resolve_privacy_tier(e_visit, source_default="sanitized_cloud") == "sanitized_cloud"

    # world_web defaults to public
    e_web = EventIn(source="world_web", event_type="news")
    assert resolve_privacy_tier(e_web, source_default=None) == "public"

    # Unknown source fallback
    e_custom = EventIn(source="custom_sensor", event_type="reading")
    assert resolve_privacy_tier(e_custom, source_default="sanitized_cloud") == "sanitized_cloud"
    assert resolve_privacy_tier(e_custom, source_default=None) == "local_only"


def test_compute_dedupe_hash():
    """Verify compute_dedupe_hash is deterministic and 64 hex characters."""
    fixed_ts = datetime(2026, 11, 14, 12, 0, 0, tzinfo=timezone.utc)
    event1 = EventIn(
        source="terminal",
        event_type="command",
        timestamp=fixed_ts,
        title="Git commit",
        content_text="git commit -m 'Initial commit'",
        raw_payload={"cwd": "/app"},
    )
    hash1 = compute_dedupe_hash(event1)
    assert len(hash1) == 64
    assert hash1.isalnum()

    # Identical content yields identical hash
    event2 = EventIn(
        source="terminal",
        event_type="command",
        timestamp=fixed_ts,
        title="Git commit",
        content_text="git commit -m 'Initial commit'",
        raw_payload={"cwd": "/app"},
    )
    assert compute_dedupe_hash(event2) == hash1

    # Different content yields different hash
    event3 = EventIn(
        source="terminal",
        event_type="command",
        timestamp=fixed_ts,
        title="Git commit",
        content_text="git commit -m 'Different message'",
        raw_payload={"cwd": "/app"},
    )
    assert compute_dedupe_hash(event3) != hash1


# ============================================================================
# PostgresMemoryStore Hermetic Unit Tests (via In-Memory Connection Double)
# ============================================================================


@pytest.fixture
def memory_store(tmp_path: Path):
    """Provides PostgresMemoryStore wired with in-memory connection double."""
    config = load_config(tmp_path)
    factory = create_in_memory_connection_factory()
    store = PostgresMemoryStore(config=config, connection_factory=factory)
    store.ensure_schema()
    return store


def test_store_ensure_schema_and_upsert_permission(memory_store: PostgresMemoryStore):
    """Verify source permissions upsert and foreign key registration."""
    memory_store.upsert_source_permission(
        source="browser_extension",
        allowed=True,
        paused=False,
        default_privacy_tier="sanitized_cloud",
        retention_days=60,
    )

    # Ingest event under this source to verify source permission took effect
    event = EventIn(
        source="browser_extension",
        event_type="browser_search",
        title="Python documentation",
        content_text="Searching python async",
    )
    record, created = memory_store.ingest_event(event)
    assert created is True
    assert record.privacy_tier == "sanitized_cloud"


def test_store_ingest_event_happy_path_and_scrubbing(memory_store: PostgresMemoryStore):
    """Verify clean ingestion, secret scrubbing before persisting, and record structure."""
    event = EventIn(
        source="terminal",
        event_type="cmd",
        title="Execute script with API key sk-proj-123456789012345678901234567890",
        content_text="curl -H 'Authorization: Bearer secret_bearer_token' https://api.openai.com",
        raw_payload={"token": "ghp_1234567890abcdef1234567890abcdef1234", "retries": 3},
    )
    record, created = memory_store.ingest_event(event)

    assert created is True
    assert isinstance(record, EventRecord)
    assert record.source == "terminal"
    assert record.privacy_tier == "local_only"

    # Title, content, and payload must be scrubbed
    assert "sk-proj-" not in record.title
    assert "secret_bearer_token" not in record.content_text
    assert "Bearer [REDACTED]" in record.content_text
    assert "ghp_" not in record.raw_payload["token"]
    assert record.raw_payload["token"] == "[REDACTED]"
    assert record.raw_payload["retries"] == 3


def test_store_ingest_duplicate_event_is_idempotent(memory_store: PostgresMemoryStore):
    """Verify duplicate dedupe_hash returns (existing_record, False) idempotently."""
    ts = datetime(2026, 11, 14, 10, 0, 0, tzinfo=timezone.utc)
    event1 = EventIn(
        source="laptop_file",
        event_type="file_edit",
        timestamp=ts,
        title="Editing main.py",
        content_text="print('hello')",
    )
    record1, created1 = memory_store.ingest_event(event1)
    assert created1 is True

    # Ingest duplicate
    event2 = EventIn(
        source="laptop_file",
        event_type="file_edit",
        timestamp=ts,
        title="Editing main.py",
        content_text="print('hello')",
    )
    record2, created2 = memory_store.ingest_event(event2)
    assert created2 is False
    assert record2.id == record1.id
    assert record2.dedupe_hash == record1.dedupe_hash


def test_store_ingest_dropped_when_source_blocked_or_paused(memory_store: PostgresMemoryStore):
    """Verify ingest_event drops cleanly if source is blocked or paused."""
    # 1. Blocked source
    memory_store.upsert_source_permission(
        source="blocked_sensor",
        allowed=False,
        paused=False,
    )
    event_blocked = EventIn(source="blocked_sensor", event_type="sample")
    record_b, created_b = memory_store.ingest_event(event_blocked)
    assert created_b is False

    # Ensure not present in unconsolidated events
    unconsolidated = memory_store.list_unconsolidated_events("local_only")
    assert not any(e.source == "blocked_sensor" for e in unconsolidated)

    # 2. Paused source
    memory_store.upsert_source_permission(
        source="paused_sensor",
        allowed=True,
        paused=True,
    )
    event_paused = EventIn(source="paused_sensor", event_type="sample")
    record_p, created_p = memory_store.ingest_event(event_paused)
    assert created_p is False

    unconsolidated = memory_store.list_unconsolidated_events("local_only")
    assert not any(e.source == "paused_sensor" for e in unconsolidated)


def test_store_list_unconsolidated_events_filtering_and_order(memory_store: PostgresMemoryStore):
    """Verify list_unconsolidated_events filters by tier, respects limit, and orders by timestamp."""
    base_ts = datetime(2026, 11, 14, 8, 0, 0, tzinfo=timezone.utc)

    # Ingest 3 local_only events at staggered timestamps
    e1 = EventIn(
        source="terminal",
        event_type="cmd",
        timestamp=datetime(2026, 11, 14, 8, 30, 0, tzinfo=timezone.utc),
        content_text="cmd 2",
    )
    e2 = EventIn(
        source="terminal",
        event_type="cmd",
        timestamp=datetime(2026, 11, 14, 8, 10, 0, tzinfo=timezone.utc),
        content_text="cmd 1",
    )
    e3 = EventIn(
        source="terminal",
        event_type="cmd",
        timestamp=datetime(2026, 11, 14, 8, 50, 0, tzinfo=timezone.utc),
        content_text="cmd 3",
    )

    # Ingest 1 public event
    e_pub = EventIn(
        source="world_web",
        event_type="news",
        timestamp=datetime(2026, 11, 14, 8, 15, 0, tzinfo=timezone.utc),
        content_text="World news article",
    )

    memory_store.ingest_event(e1)
    memory_store.ingest_event(e2)
    memory_store.ingest_event(e3)
    memory_store.ingest_event(e_pub)

    # Query local_only events
    local_events = memory_store.list_unconsolidated_events("local_only", limit=10)
    assert len(local_events) == 3
    # Check ascending order: cmd 1 (8:10), cmd 2 (8:30), cmd 3 (8:50)
    assert [e.content_text for e in local_events] == ["cmd 1", "cmd 2", "cmd 3"]

    # Query public events
    pub_events = memory_store.list_unconsolidated_events("public", limit=10)
    assert len(pub_events) == 1
    assert pub_events[0].content_text == "World news article"

    # Test limit
    limited = memory_store.list_unconsolidated_events("local_only", limit=2)
    assert len(limited) == 2
    assert [e.content_text for e in limited] == ["cmd 1", "cmd 2"]


def test_store_mark_events_consolidated(memory_store: PostgresMemoryStore):
    """Verify mark_events_consolidated updates consolidated_at and handles empty list."""
    # Empty list must not fail
    memory_store.mark_events_consolidated([])

    e1 = EventIn(source="ai_chat", event_type="turn", content_text="Explain RAG")
    e2 = EventIn(source="ai_chat", event_type="turn", content_text="Explain bi-temporal")
    rec1, _ = memory_store.ingest_event(e1)
    rec2, _ = memory_store.ingest_event(e2)

    unconsolidated_before = memory_store.list_unconsolidated_events("local_only")
    assert len(unconsolidated_before) == 2

    # Consolidate rec1
    memory_store.mark_events_consolidated([rec1.id])

    unconsolidated_after = memory_store.list_unconsolidated_events("local_only")
    assert len(unconsolidated_after) == 1
    assert unconsolidated_after[0].id == rec2.id


def test_store_ingest_event_single_connection_acquisition_and_persistent_thread_local(tmp_path: Path):
    """Verify connection_factory is called exactly once per ingest_event and thread-local conn is cached."""
    config = load_config(tmp_path)

    # 1. Verify single connection acquisition per ingest_event with mock factory
    factory_calls = 0
    base_factory = create_in_memory_connection_factory()

    def counting_factory():
        nonlocal factory_calls
        factory_calls += 1
        return base_factory()

    store = PostgresMemoryStore(config=config, connection_factory=counting_factory)
    store.ensure_schema()
    baseline_calls = factory_calls

    event = EventIn(
        source="counted_source",
        event_type="test_type",
        title="Testing single acquisition",
        content_text="Check call count",
    )
    store.ingest_event(event)

    # Ingestion must acquire connection exactly once (not twice)
    assert factory_calls == baseline_calls + 1, (
        f"Expected exactly 1 connection acquisition per ingest_event, but got {factory_calls - baseline_calls}"
    )

    # 2. Verify thread-local persistent connection caching and close() behavior
    mock_conn = MagicMock()
    mock_conn.closed = False
    mock_conn.transaction.return_value.__enter__.return_value = mock_conn

    with patch("pime_brain.db.psycopg.connect", return_value=mock_conn) as mock_connect:
        pg_store = PostgresMemoryStore(config=config)
        with pg_store.get_connection() as c1:
            assert c1 is mock_conn
        with pg_store.get_connection() as c2:
            assert c2 is mock_conn

        # Reuses single persistent connection across operations
        assert mock_connect.call_count == 1

        # Closes cleanly
        pg_store.close()
        mock_conn.close.assert_called_once()
        assert getattr(pg_store._local, "conn", None) is None


# ============================================================================
# Live Integration Test (Skipped if TCP :5433 unconnectable in sandbox)
# ============================================================================


@pytest.mark.skipif(
    not is_postgres_connectable(),
    reason="Live PostgreSQL at 127.0.0.1:5433 is not connectable in this environment",
)
def test_live_postgres_ingestion_gate(tmp_path: Path):
    """Live integration test against PostgreSQL container on 127.0.0.1:5433."""
    config = load_config(tmp_path)
    store = PostgresMemoryStore(config=config)
    store.ensure_schema()

    prefix = f"test_{uuid4().hex[:8]}"
    store.upsert_source_permission(
        source=f"{prefix}_source",
        allowed=True,
        default_privacy_tier="sanitized_cloud",
    )

    event = EventIn(
        source=f"{prefix}_source",
        event_type="test_event",
        title="Live Postgres check with key sk-proj-123456789012345678901234567890",
        content_text="Verifying real postgres behavior",
    )

    rec, created = store.ingest_event(event)
    assert created is True
    assert "sk-proj-" not in rec.title
    assert rec.privacy_tier == "sanitized_cloud"

    # Duplicate check
    _, created_dup = store.ingest_event(event)
    assert created_dup is False

    # List & consolidate
    unconsolidated = store.list_unconsolidated_events("sanitized_cloud")
    matching = [e for e in unconsolidated if e.id == rec.id]
    assert len(matching) == 1

    store.mark_events_consolidated([rec.id])
    unconsolidated_post = store.list_unconsolidated_events("sanitized_cloud")
    assert not any(e.id == rec.id for e in unconsolidated_post)
